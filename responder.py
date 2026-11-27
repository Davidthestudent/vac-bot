"""
Отклики на вакансии из таблицы профиля (profiles/<dir>/vacancies.xlsx).

  python responder.py --profile pa    → Product / Data Analyst (David): текст из hooks.py (набор pa), TG или email, CV из profiles/product_analyst/
  python responder.py --profile ai    → AI / LLM Engineer (David): текст из hooks.py (набор ai), TG или email, CV из profiles/ai_engineer/
  python responder.py --profile hr    → HR another user: фиксированный шаблон message_template.txt, только TG, всегда с PDF

  --max-age-days N   писать только по постам не старше N дней (по умолчанию 3: по свежим постам отвечают в 1.5 раза чаще)
  --include-rf       не пропускать вакансии «только РФ / гражданство РФ / офис без удалёнки» (по умолчанию пропускаются)
  --all / --since-hours N   какие прогоны vac_bot брать (по умолчанию только последний)

DRY_RUN=true в .env → только предпросмотр, ничего не отправляется.
Первый запуск с новой send_session спросит телефон и код Telegram владельца аккаунта.
"""
import re
import sys
import asyncio
import smtplib
import pandas as pd
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.tl.types import User as TgUser
from datetime import datetime, timedelta
import os
from dotenv import load_dotenv

from profiles import get_profile
import hooks

load_dotenv()

# ── CONFIG ────────────────────────────────────────────────────────────────────
PROFILE            = get_profile()
ANTHROPIC_API_KEY  = os.getenv("ANTHROPIC_API_KEY")
API_ID             = int(os.getenv("TG_API_ID"))
API_HASH           = os.getenv("TG_API_HASH")
# почта: у профиля может быть свой ящик (email_env = "PO" → EMAIL_FROM_PO / EMAIL_PASSWORD_PO); без них письма этого профиля выключены
_EMAIL_SUFFIX      = ("_" + PROFILE["email_env"]) if PROFILE.get("email_env") else ""
EMAIL_FROM         = os.getenv("EMAIL_FROM" + _EMAIL_SUFFIX)
EMAIL_PASSWORD     = os.getenv("EMAIL_PASSWORD" + _EMAIL_SUFFIX)
DRY_RUN            = os.getenv("DRY_RUN", "true").lower() == "true"
# --all: брать все строки без отклика (старое поведение); --since-hours N: строки прогонов за N часов;
# по умолчанию — только строки последнего прогона vac_bot.py
ALL_RUNS           = "--all" in sys.argv
SINCE_HOURS        = int(sys.argv[sys.argv.index("--since-hours") + 1]) if "--since-hours" in sys.argv else 0
# --max-age-days N: только посты не старше N дней (0 — без ограничения); --include-rf: не пропускать РФ/офис
MAX_AGE_DAYS       = int(sys.argv[sys.argv.index("--max-age-days") + 1]) if "--max-age-days" in sys.argv else PROFILE.get("max_post_age_days", 3)
INCLUDE_RF         = "--include-rf" in sys.argv
_BASE              = os.path.dirname(os.path.abspath(__file__))
RESP_LOCK          = os.path.join(_BASE, ".responder.lock")   # пока responder держит таблицу в памяти, watch.py не пишет в неё
WATCH_LOCK         = os.path.join(_BASE, ".watch.lock")

RESUME_FILE    = PROFILE["resume"]
CV_FILE        = PROFILE["cv"]
XLSX_FILE      = PROFILE["xlsx"]
HOOKS_PROFILE  = PROFILE.get("hooks")        # набор крючков hooks.py (pa | ai); None → только шаблон
DELAY_BETWEEN  = PROFILE["delay"]
TARGET_ROLES   = [r.lower() for r in PROFILE["target_roles"]]
SKIP_ROLES     = [r.lower() for r in PROFILE["skip_roles"]]
SKIP_COMPANIES = [c.lower() for c in PROFILE.get("skip_companies", [])]
EMAIL_ENABLED  = PROFILE.get("email_enabled", True) and bool(EMAIL_FROM and EMAIL_PASSWORD) and "--tg-only" not in sys.argv   # --tg-only: только Telegram, без email

with open(PROFILE["channels_file"], encoding="utf-8") as f:
    CHANNEL_NAMES = {l.split("#", 1)[0].strip().lstrip("@").lower() for l in f if l.split("#", 1)[0].strip()}


# ── CONTACT EXTRACTION ────────────────────────────────────────────────────────

EMAIL_DOMAINS = {"gmail", "mail", "yandex", "outlook", "hotmail", "icloud", "protonmail", "proton", "yahoo",
                 "bk", "inbox", "list", "rambler", "ya", "me", "live", "gmx", "web"}

# служебные username (каналы, боты, чаты): слово целиком или на границе "_", а не подстрока (чтобы не резать @DianaXachatryan)
NOT_PERSON_RE = re.compile(r"(?:^|_)(?:channel|chat|bot|jobs?|vacanc\w*|vakansi\w*|career\w*|hr_?hub|team|official|news|digest|hiring|feed|company|group|media)(?:_|$)"
                           r"|(?:channel|chat|bot|jobs?|hub|feed)$", re.I)      # «_work» не исключаем: @ivan_work обычно человек

def _known_channels() -> set[str]:
    """Юзернеймы каналов всех профилей (channels.txt) и всё, что find_channels распознал как канал (channel_scores.json)."""
    from profiles import PROFILES
    import json
    out = set(CHANNEL_NAMES)
    for prof in PROFILES.values():
        for path in (prof.get("channels_file"), prof.get("core_channels_file")):
            if path and os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    out |= {l.split("#", 1)[0].strip().lstrip("@").lower() for l in f if l.split("#", 1)[0].strip()}
        sc = prof.get("channel_scores")
        if sc and os.path.exists(sc):
            try:
                out |= {u.lower() for u, v in json.load(open(sc, encoding="utf-8")).items() if v.get("ok") or v.get("why") == "private"}
            except Exception:
                pass
    return out


KNOWN_CHANNELS = _known_channels()
# строки-футеры каналов: подписки, реклама, источник — юзернеймы оттуда не контакты
FOOTER_LINE_RE = re.compile(r"подписаться|подписывайтесь|подписывайся|наши каналы|наш канал|subscribe|join (?:our|the) channel|реклам|"
                            r"разместить (?:вакансию|объявление)|источник|source:|ещ[её] вакансии|больше вакансий|все вакансии|другие вакансии|"
                            r"boost|бусти|поддержать канал|персональный подбор|открыть пост|job_ftch|вопросы спикерам", re.I)
# строки, где обычно указан контакт
CONTACT_LINE_RE = re.compile(r"контакт|contact|писать|пишите|написать|связ[аьи]|отклик|apply|\bhr\b|рекрутер|recruiter|telegram|\btg\b|"
                             r"почт|e-?mail|резюме (?:на|в|слать|отправ|присыла)|cv (?:to|at)|reach (?:out|me)|dm\b|личк", re.I)
BARE_CONTACT_RE = re.compile(r"(?:контакт\w*(?: для связи)?|telegram|\btg|тг)\s*[:：\-–]\s*@?([A-Za-z][A-Za-z0-9_]{4,31})\s*(?:\+\s*cv)?\s*$", re.I | re.M)


def strip_footer(text: str) -> str:
    return "\n".join(l for l in (text or "").split("\n") if not FOOTER_LINE_RE.search(l))


def is_channel_handle(handle: str, own_channel: str | None = None) -> bool:
    low = handle.lower()
    return low == (own_channel or "").lower() or low in KNOWN_CHANNELS or bool(NOT_PERSON_RE.search(low))


def _first_handle(text: str, own_channel: str | None = None) -> str | None:
    # (?<![A-Za-z0-9.%+-]) — не брать @gmail из адресов вида name@gmail.com; "_" и "*" разрешены (markdown-обёртка)
    handles = re.findall(r"(?<![A-Za-z0-9.%+\-])@([A-Za-z0-9_]{5,32})\b", text)
    body = text[:-40] if len(text) >= 3990 else text          # raw_text обрезан до 4000 символов: хвост может быть половиной ссылки
    handles += re.findall(r"t\.me/(?!joinchat|addlist|\+)([A-Za-z0-9_]{5,32})\b(?!/\d)", body)   # t.me/user, но не t.me/channel/123
    handles += BARE_CONTACT_RE.findall(text)                   # «Контакт для связи: Gorskines» без @
    for m in handles:
        m = m.rstrip("_") if re.search(r"__" + re.escape(m) + r"\b", text) else m   # markdown __@user__ -> user
        if is_channel_handle(m, own_channel):
            continue
        return m
    return None


def extract_contact(text: str, own_channel: str | None = None, want_email: bool = True) -> tuple[str, str] | None:
    """(«telegram», user) | («email», addr) | None. Футер канала отбрасывается; сначала строки «Контакты: …», потом весь текст."""
    body = strip_footer(text)
    contact_lines = [l for l in body.split("\n") if CONTACT_LINE_RE.search(l)]
    for line in contact_lines:                                  # 1) Telegram в строках «Контакты: …»
        tg = _first_handle(line, own_channel)
        if tg:
            return "telegram", tg
    tg = _first_handle(body, own_channel)                       # 2) Telegram где угодно в тексте без футера
    if tg:
        return "telegram", tg
    if want_email:                                              # 3) email: сначала строки с контактами, потом весь текст
        for line in contact_lines + [body]:
            em = extract_email(line)
            if em:
                return "email", em
    return None


def extract_telegram_username(text: str, own_channel: str | None = None) -> str | None:
    c = extract_contact(text, own_channel, want_email=False)
    return c[1] if c else None


def extract_email(text: str) -> str | None:
    match = re.search(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", text)
    if match:
        email = match.group(0)
        if not any(s in email.lower() for s in ["noreply", "no-reply", "donotreply"]):
            return email
    return None


# ── MESSAGE: TEMPLATE ─────────────────────────────────────────────────────────

def load_template_blocks(path: str) -> dict[str, str]:
    """Файл вида '=== TG ===' / '=== EN ===' / '=== EMAIL ===' / '=== EMAIL_EN ===' → {block: text}. Строки с # игнорируются."""
    blocks, cur = {}, None
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#"):
                continue
            m = re.match(r"^===\s*(\w+)\s*===\s*$", line.strip())
            if m:
                cur = m.group(1).upper()
                blocks[cur] = ""
            elif cur:
                blocks[cur] += line
    return {k: v.strip() + "\n" for k, v in blocks.items()}


def is_english(text: str) -> bool:
    return not re.search(r"[а-яА-ЯёЁ]", text or "")


DE_RE = re.compile(r"\b(?:und|für|mit|wir suchen|m/w/d|w/m/d|d/m/w|ihre|unser\w*|stelle|gehalt|bewerbung|erfahrung|kenntnisse|aufgaben)\b", re.I)


def render_template(blocks: dict, title: str, company: str, vacancy_text: str, contact_type: str = "telegram") -> str:
    key = "EN" if (is_english(title) and is_english(vacancy_text[:400]) and "EN" in blocks) else "TG"
    if key == "EN" and "DE" in blocks and len(DE_RE.findall(vacancy_text[:1500])) >= 3:
        key = "DE"                                           # немецкий пост → немецкий блок, если он есть
    if contact_type == "email":
        if key in ("EN", "DE") and f"EMAIL_{key}" in blocks:
            key = f"EMAIL_{key}"
        elif key == "TG" and "EMAIL" in blocks:
            key = "EMAIL"
    tpl = blocks.get(key) or blocks.get("TG") or next(iter(blocks.values()))
    company = "" if company is None or str(company).strip().lower() in ("", "nan", "none") else str(company).strip()
    if company:
        company_part = f" at {company}" if key.endswith("EN") else f" bei {company}" if key.endswith("DE") else f" в {company}"
    else:
        company_part = ""
    # в тексте письма оставляем только название роли: без зарплаты, города, ссылок и хвостов после " | "
    title = re.sub(r"\[\s*([^\]]+?)\s*\]\([^)]*\)", r"\1", title)
    title = re.sub(r"https?://\S+", "", title)
    title = re.sub(r"^[^\w(]+", "", title).strip()      # ведущие эмодзи/маркеры: "📃Product Analyst" -> "Product Analyst"
    title = re.split(r"\s+\|\s+|\s+(?:от|до)\s+\d|\s+\d{2,3}\s?\d{3}|\s+в\s+компани", title)[0]
    # "Data Analyst / Компания" -> "Data Analyst", но "Маркетинговый / Продуктовый аналитик" оставляем целиком
    if " / " in title:                                   # делим только вне скобок: «Аналитик (LLM / AI / Risk)» остаётся целым
        depth, cut = 0, -1
        for i, ch in enumerate(title):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0 and title.startswith(" / ", i):
                cut = i
                break
        head = title[:cut] if cut > 0 else title
        if cut > 0 and hooks.ROLE_HEAD_RE.search(head):
            title = head
    title = re.sub(r"^(?:(?:открыта\s+)?вакансия[:\s]+|позиция[:\s]+|должность[:\s]+|position[:\s]+|(?:ищем|ищу|требуется|нужен|нужна)\s+)", "", title.strip(), flags=re.I)
    title = title.strip(" .,;:!…")
    title = title[:1].upper() + title[1:]
    return tpl.format(title=title, company_part=company_part, company=company).strip()


# ── MESSAGE: CLAUDE (default profile) ─────────────────────────────────────────

def claude_available() -> bool:
    if not ANTHROPIC_API_KEY:
        return False
    try:
        import anthropic
        anthropic.Anthropic(api_key=ANTHROPIC_API_KEY).messages.create(
            model="claude-haiku-4-5-20251001", max_tokens=5, messages=[{"role": "user", "content": "ping"}])
        return True
    except Exception as e:
        print(f"[claude] недоступен ({e.__class__.__name__}) → шаблон")
        return False


def generate_message_claude(vacancy_text: str, contact_type: str, resume: str, title: str, company: str) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    opening = f"Привет, пишу по поводу вакансии {title}" + (f" в {company}" if company else "") + "."
    if contact_type == "telegram":
        prompt = f"""Напиши короткое сообщение рекрутеру в Telegram.

Первая строка строго: "{opening}"
Затем РОВНО два предложения: в каждом один конкретный факт из резюме с цифрой, который совпадает с задачей из вакансии.
Последняя строка строго: "Резюме во вложении." (или "My CV is attached." если вакансия на английском)
Всего не больше 350 символов между первой и последней строкой. Пиши как живой человек, коротко и по делу.

Запрещено:
- длинное тире (—), используй обычное (-)
- "буду рад", "спасибо за внимание", "с уважением", "идеально подхожу", "сильный опыт", "уверен"
- перечисления списком, эмодзи, восклицательные знаки кроме первой строки
- пересказывать вакансию или резюме целиком

Пиши на языке вакансии (русский или английский).
Верни только текст, без заголовков и пояснений.

ВАКАНСИЯ:
{vacancy_text[:1500]}

МОЁ РЕЗЮМЕ:
{resume}"""
        max_tokens = 200
    else:
        prompt = f"""Напиши сопроводительное письмо на email (150-200 слов).

Начни с: "{opening}"
Затем коротко — почему подходишь, опираясь только на факты из резюме.
Без "спасибо за внимание", без "буду рад рассмотреть", без длинного тире (—).
Пиши на языке вакансии. Верни только текст письма.

ВАКАНСИЯ:
{vacancy_text[:2000]}

МОЁ РЕЗЮМЕ:
{resume}"""
        max_tokens = 500
    response = client.messages.create(
        model="claude-haiku-4-5-20251001", max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.content[0].text.strip().replace("—", "-")




# ── SENDERS ───────────────────────────────────────────────────────────────────

APPLICATION_RE = re.compile(r"ваканси|vacancy|position|role|резюме|\bcv\b|отклик", re.I)


async def chat_status(username: str, client: TelegramClient, days: int) -> dict:
    """Что уже есть в чате: был ли наш отклик за последние N дней, есть ли входящие, сколько сообщений."""
    try:
        msgs = await client.get_messages(username, limit=40)
    except Exception:
        return {"recent_application": False, "has_incoming": False, "count": 0}
    from datetime import timezone
    since = datetime.now(timezone.utc) - __import__("datetime").timedelta(days=days)
    recent = any(m.out and m.date >= since and (m.media or APPLICATION_RE.search(m.message or "")) for m in msgs)
    incoming = any(not m.out for m in msgs)
    return {"recent_application": recent, "has_incoming": incoming, "count": len(msgs)}


async def clear_own_history(username: str, client: TelegramClient) -> bool:
    """Удаляет переписку только у себя (revoke=False); у собеседника ничего не меняется."""
    try:
        await client.delete_dialog(username, revoke=False)
        return True
    except Exception as e:
        print(f"    не удалось очистить чат @{username}: {e}")
        return False


async def _send(username: str, text: str, client: TelegramClient):
    if PROFILE.get("require_cv", True):
        await client.send_file(username, CV_FILE, caption=text)   # PDF обязателен
    elif os.path.exists(CV_FILE):
        await client.send_file(username, CV_FILE, caption=text)
    else:
        await client.send_message(username, text)


ACCOUNT_LIMITED = False   # Telegram вернул PEER_FLOOD: аккаунт временно не может писать не-контактам


async def send_telegram_message(username: str, text: str, client: TelegramClient) -> bool:
    global ACCOUNT_LIMITED
    try:
        await _send(username, text, client)
        return True
    except FloodWaitError as e:
        print(f"    Flood wait @{username}: ждём {e.seconds} сек...")
        await asyncio.sleep(e.seconds + 2)
        try:
            await _send(username, text, client)
            return True
        except Exception as retry_e:
            print(f"    Retry failed @{username}: {retry_e}")
            return False
    except Exception as e:
        print(f"    Telegram error @{username}: {e}")
        if "spam-reported" in str(e) or "PeerFlood" in type(e).__name__:
            ACCOUNT_LIMITED = True
        return False


def send_email_message(to_email: str, subject: str, body: str) -> bool:
    try:
        msg = MIMEMultipart()
        msg["From"] = EMAIL_FROM
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.attach(MIMEText(body, "plain", "utf-8"))
        if os.path.exists(CV_FILE):
            with open(CV_FILE, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", f'attachment; filename="{os.path.basename(CV_FILE)}"')
            msg.attach(part)
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=45) as server:
            server.starttls()
            server.login(EMAIL_FROM, EMAIL_PASSWORD)
            server.sendmail(EMAIL_FROM, to_email, msg.as_string())
        return True
    except Exception as e:
        print(f"    Email error → {to_email}: {e}")
        return False


# ── MAIN ──────────────────────────────────────────────────────────────────────

def sibling_email_contacts() -> dict[str, str]:
    """email (lower) → имя профиля: адреса, на которые уже писали из других профилей с той же send_session."""
    from profiles import PROFILES
    out: dict[str, str] = {}
    for key, prof in PROFILES.items():
        if key == PROFILE["name_key"] or prof["send_session"] != PROFILE["send_session"] or not os.path.exists(prof["xlsx"]):
            continue
        try:
            used = pd.read_excel(prof["xlsx"], usecols=["contact_used"], dtype=str)["contact_used"].dropna()
        except Exception:
            continue
        for c in used:
            c = str(c).strip().lower()
            if "@" in c and not c.startswith("@"):
                out.setdefault(c, key)
    return out


STRICT_SKIP_RE = re.compile(PROFILE["skip_regex"], re.I) if PROFILE.get("strict_skip") and PROFILE.get("skip_regex") else None


def is_target_role(title: str) -> bool:
    t = str(title).lower()
    if STRICT_SKIP_RE and STRICT_SKIP_RE.search(t):
        return False                 # профиль ai: стажировки, junior, head/director, разметка и т.п. не пишем даже при целевой роли
    has_target = any(role in t for role in TARGET_ROLES)
    if any(skip in t for skip in SKIP_ROLES):
        # "Data Scientist/ML Engineer" — оставляем (есть целевая роль), кроме Data Engineer; чистые DE/ML/BI dev — нет
        if not has_target or re.search(r"data[\s-]*engineer|инженер\w* данных|дата.?инженер", t):
            return False
    return has_target


async def main():
    print(f"Профиль: {PROFILE['label']}  | таблица: {os.path.basename(XLSX_FILE)} | CV: {os.path.basename(CV_FILE)}")

    if PROFILE.get("require_cv", True) and not os.path.exists(CV_FILE):
        print(f"СТОП: PDF-резюме '{CV_FILE}' не найден, а профиль требует вложение при каждом отклике.")
        return
    if not os.path.exists(XLSX_FILE):
        print(f"Файл {XLSX_FILE} не найден. Сначала запусти: python vac_bot.py --profile {PROFILE['name_key']}")
        return

    resume = open(RESUME_FILE, encoding="utf-8").read().strip() if os.path.exists(RESUME_FILE) else ""

    # Как пишем сообщение: Claude (если профиль разрешает и ключ рабочий) или шаблон
    use_claude = PROFILE.get("use_claude", False) and claude_available()
    use_template = bool(PROFILE.get("template")) and os.path.exists(PROFILE["template"])
    template_blocks = load_template_blocks(PROFILE["template"]) if use_template else {}
    if not use_claude and not use_template and HOOKS_PROFILE not in hooks.HOOK_SETS:
        print(f"СТОП: у профиля нет ни шаблона, ни набора крючков hooks.py ('{HOOKS_PROFILE}')")
        return
    print("Текст откликов: " + ("Claude" if use_claude else f"шаблон {os.path.basename(PROFILE['template'])}" if use_template
                                else f"hooks.py (набор '{HOOKS_PROFILE}', крючки по тексту вакансии)"))

    # dtype=str: пустые колонки (applied_at, contact_used) иначе читаются как float64,
    # и pandas 3 не даёт записать в них строку с датой
    # watch.py может в этот момент дописывать таблицу: ждём его короткую запись, потом ставим свой lock,
    # чтобы наблюдатель не перезаписал файл, пока мы держим df в памяти
    import time as _time
    _t0 = _time.time()
    while os.path.exists(WATCH_LOCK) and _time.time() - _t0 < 120:
        _time.sleep(1)
    open(RESP_LOCK, "w").close()

    df = pd.read_excel(XLSX_FILE, dtype=str)
    for col in ("applied_at", "contact_used", "tg_contact", "company", "title", "raw_text", "notes", "parsed_at", "run_id"):
        if col not in df.columns:
            df[col] = ""
        df[col] = df[col].fillna("").astype(str).replace("nan", "")
    df.loc[df["run_id"] == "", "run_id"] = df["parsed_at"]      # строки до появления run_id: прогон = parsed_at

    # Другие профили того же человека (одна send_session): на их email-контакты повторно не пишем.
    # Для Telegram дубли ловит chat_status по реальной переписке, здесь нужна только почта.
    sibling_contacts = sibling_email_contacts()
    if sibling_contacts:
        print(f"Контактов из соседних профилей (не дублируем): {len(sibling_contacts)}")

    unapplied = df[df["applied_at"].isna() | (df["applied_at"] == "")].copy()
    pending = unapplied[unapplied["title"].apply(is_target_role)].copy()
    print(f"Без отклика: {len(unapplied)} | Подходящих ролей: {len(pending)} | Пропущено (не та роль): {len(unapplied) - len(pending)}")

    # Только свежие кандидаты: последний прогон vac_bot.py (или прогоны за --since-hours), старые строки не трогаем
    latest_run = max((r for r in df["run_id"] if r), default="")
    if not ALL_RUNS and latest_run:
        before = len(pending)
        if SINCE_HOURS:
            cutoff = (datetime.now() - timedelta(hours=SINCE_HOURS)).strftime("%Y-%m-%d %H:%M")
            pending = pending[pending["run_id"] >= cutoff]
            print(f"Только прогоны за последние {SINCE_HOURS} ч (с {cutoff}): {len(pending)} из {before}")
        else:
            pending = pending[pending["run_id"] == latest_run]
            print(f"Только последний прогон ({latest_run}): {len(pending)} из {before}  "
                  f"(--all — взять все без отклика, --since-hours N — прогоны за N часов)")

    # Свежесть: по постам до 3 дней отвечают ~58% рекрутёров, по постам старше недели ~38% и почти нет собесов
    pending["_posted"] = pd.to_datetime(pending["posted_at"], errors="coerce")
    if MAX_AGE_DAYS:
        cutoff_dt = datetime.now() - timedelta(days=MAX_AGE_DAYS)
        before = len(pending)
        pending = pending[pending["_posted"].isna() | (pending["_posted"] >= cutoff_dt)]
        print(f"Не старше {MAX_AGE_DAYS} дн. (с {cutoff_dt:%Y-%m-%d %H:%M}): {len(pending)} из {before}  (--max-age-days N, 0 — без ограничения)")
    pending = pending.sort_values("_posted", ascending=False, na_position="last")   # самые свежие первыми

    if DRY_RUN:
        print("=" * 60)
        print("DRY RUN — сообщения НЕ отправляются, только предпросмотр")
        print("=" * 60)

    # Telegram-клиент: при DRY_RUN не требуем авторизации новой сессии
    tg_client = TelegramClient(PROFILE["send_session"], API_ID, API_HASH)
    tg_ready = False
    if DRY_RUN:
        await tg_client.connect()
        tg_ready = await tg_client.is_user_authorized()
        if not tg_ready:
            print(f"(сессия {os.path.basename(PROFILE['send_session'])} не авторизована — при реальной отправке "
                  f"скрипт спросит телефон и код владельца аккаунта)")
    else:
        await tg_client.start()
        tg_ready = True
        me = await tg_client.get_me()
        print(f"Отправка от аккаунта: {me.first_name} @{me.username or ''}")

    applied = skipped = skipped_rf = 0
    sent_tg = sent_email = 0
    emails_this_run: dict[str, str] = {}     # адрес -> заголовок вакансии, по которой уже написали
    tg_this_run: dict[str, str] = {}         # @username -> заголовок вакансии
    for idx, row in pending.iterrows():
        raw = str(row.get("raw_text", "") or "")
        title = str(row.get("title", "") or "").strip()[:80]
        company = str(row.get("company", "") or "").strip()
        if company.lower() in ("nan", "none"):
            company = ""

        if hooks.is_resume(raw):
            print(f"\n[{idx}] {title} — пропуск (резюме соискателя, не вакансия)")
            skipped += 1
            continue
        if SKIP_COMPANIES and any(sc in (company + " " + raw).lower() for sc in SKIP_COMPANIES):
            print(f"\n[{idx}] {title} — пропуск (компания в стоп-листе)")
            skipped += 1
            continue

        if not INCLUDE_RF and PROFILE.get("skip_rf_office", True):
            why = hooks.is_rf_or_office(raw, PROFILE.get("office_ok_geo", False))
            if why:
                print(f"\n[{idx}] {title} — пропуск ({why}; --include-rf чтобы писать и туда)")
                skipped_rf += 1
                continue
        office = hooks.office_note(raw) if PROFILE.get("office_ok_geo") else ""
        if office:
            print(f"\n[{idx}] {title} — 🏢 {office}")

        posted = row.get("_posted")
        age = f", пост {posted:%d.%m %H:%M}" if pd.notna(posted) else ""
        print(f"\n[{idx}] {title}{age}")

        stored = str(row.get("tg_contact", "") or "").strip().lstrip("@")
        if stored and (stored.lower() in ("", "nan") or stored.lower() in EMAIL_DOMAINS or re.search(r"[\w.+-]@" + re.escape(stored) + r"\b", raw)
                       or is_channel_handle(stored, str(row.get("channel", "")))):
            stored = ""      # в tg_contact попал домен почты, канал из футера или пусто — пересчитываем
        found = ("telegram", stored) if stored else extract_contact(raw + "\n" + str(row.get("apply_link", "") or ""), str(row.get("channel", "")), EMAIL_ENABLED)
        tg_user = found[1] if found and found[0] == "telegram" else None
        email = found[1] if found and found[0] == "email" else None

        if not tg_user and not email:
            print("  — контакт не найден, пропуск")
            skipped += 1
            continue

        contact_type = "telegram" if tg_user else "email"
        contact_value = f"@{tg_user}" if tg_user else email
        print(f"  Контакт: {contact_value}")

        if email and email.lower() in emails_this_run:
            print(f"  — на {email} уже ушло письмо в этом запуске ({emails_this_run[email.lower()][:40]}), пропуск")
            if not DRY_RUN:
                df.at[idx, "applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                df.at[idx, "contact_used"] = email
                df.at[idx, "notes"] = f"covered by email for: {emails_this_run[email.lower()][:50]}" if "notes" in df.columns else ""
            skipped += 1
            continue
        if email and (df["contact_used"].str.lower() == email.lower()).any():
            print(f"  — на {email} уже писали раньше, пропуск")
            skipped += 1
            continue
        if email and email.lower() in sibling_contacts:
            print(f"  — на {email} уже писали из профиля {sibling_contacts[email.lower()]}, пропуск")
            skipped += 1
            continue

        if tg_user and tg_user.lower() in tg_this_run:
            print(f"  — @{tg_user} уже получил отклик в этом запуске ({tg_this_run[tg_user.lower()][:40]}), пропуск")
            if not DRY_RUN:
                df.at[idx, "applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                df.at[idx, "contact_used"] = f"@{tg_user}"
                df.at[idx, "notes"] = f"covered by TG message for: {tg_this_run[tg_user.lower()][:50]}"
            skipped += 1
            continue
        clear_chat = False
        if tg_user and tg_ready:
            try:
                ent = await tg_client.get_entity(tg_user)
            except Exception as e:
                print(f"  — @{tg_user}: не удалось найти в Telegram ({type(e).__name__}), пропуск")
                skipped += 1
                continue
            if not isinstance(ent, TgUser) or getattr(ent, "bot", False):
                print(f"  — @{tg_user} — это канал/группа/бот, а не человек, пропуск")
                skipped += 1
                continue
            st = await chat_status(tg_user, tg_client, PROFILE.get("resend_after_days", 30))
            if st["recent_application"]:
                print(f"  — уже откликались @{tg_user} за последние {PROFILE.get('resend_after_days', 30)} дн., пропуск")
                skipped += 1
                continue
            if st["count"] and PROFILE.get("clear_chat_before_send"):
                if st["has_incoming"]:
                    print(f"  в чате есть ответы собеседника — историю не трогаю, пишу поверх")
                else:
                    clear_chat = True
                    print(f"  старая переписка ({st['count']} сообщ., только мои) будет удалена у меня перед отправкой")

        if use_claude:
            message = generate_message_claude(raw, contact_type, resume, title, company)
        elif use_template:
            message = render_template(template_blocks, title, company, raw, contact_type)
        else:
            message = hooks.build_message(raw, title, company, contact_type, profile=HOOKS_PROFILE)   # крючки по тексту вакансии

        if DRY_RUN:
            print(f"\n{'─' * 50}\nКому: {contact_value}\nВложение: {os.path.basename(CV_FILE)}\nТекст:\n{message}\n{'─' * 50}")
            applied += 1
            if tg_user:
                tg_this_run[tg_user.lower()] = title
            elif email:
                emails_this_run[email.lower()] = title
            continue

        if contact_type == "telegram":
            if clear_chat:
                await clear_own_history(tg_user, tg_client)
            success = await send_telegram_message(tg_user, message, tg_client)
        else:
            success = send_email_message(email, f"Отклик на вакансию {title}", message)

        if success:
            print(f"  ✓ Отправлено ({contact_type}) → {contact_value}")
            df.at[idx, "applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            df.at[idx, "contact_used"] = contact_value
            applied += 1
            if contact_type == "email":
                sent_email += 1
                emails_this_run[email.lower()] = title
            else:
                sent_tg += 1
                tg_this_run[tg_user.lower()] = title
            df.to_excel(XLSX_FILE, index=False)          # сохраняем после каждого отклика
        else:
            print("  ✗ Ошибка отправки")
            skipped += 1
            if ACCOUNT_LIMITED:
                print("\nСТОП: Telegram ограничил аккаунт (PEER_FLOOD — слишком много сообщений не-контактам). "
                      "Остальные отклики не отправлены, строки остались без applied_at. Подожди несколько часов и запусти снова; статус — у @SpamBot.")
                break

        await asyncio.sleep(DELAY_BETWEEN)

    if not DRY_RUN:
        df.to_excel(XLSX_FILE, index=False)

    await tg_client.disconnect()
    if os.path.exists(RESP_LOCK):
        os.remove(RESP_LOCK)
    rf_note = f" | РФ/офис: {skipped_rf}" if skipped_rf else ""
    if DRY_RUN:
        print(f"\nПредпросмотр: {applied} | Пропущено: {skipped}{rf_note}")
    else:
        print(f"\nОтправлено: {applied} (Telegram: {sent_tg}, email: {sent_email}) | Пропущено: {skipped}{rf_note}")
    if DRY_RUN:
        print("Чтобы реально отправить — поставь DRY_RUN=false в .env")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    finally:
        if os.path.exists(RESP_LOCK):
            os.remove(RESP_LOCK)
