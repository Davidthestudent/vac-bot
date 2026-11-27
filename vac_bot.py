import re
import json
import asyncio
import pandas as pd
from telethon import TelegramClient
from datetime import datetime, timedelta
import os
import sys
from dotenv import load_dotenv
from telethon.errors import UsernameInvalidError, UsernameNotOccupiedError

from profiles import get_profile
import ocr

load_dotenv()

# ── PROFILE ───────────────────────────────────────────────────────────────────
# python vac_bot.py --profile pa   → Product / Data Analyst, Data Scientist (David)   profiles/product_analyst/
# python vac_bot.py --profile ai   → AI / LLM / ML Engineer (David)                    profiles/ai_engineer/
# python vac_bot.py --profile hr   → HR / Recruiting, только удалёнка another user         profiles/hr_recruiting/
# Флаги: --rescan-days N (перечитать N дней, игнорируя state), --ocr-all (OCR скриншотов во всех каналах)
PROFILE = get_profile()

API_ID            = int(os.getenv("TG_API_ID"))
API_HASH          = os.getenv("TG_API_HASH")
STATE_FILE        = PROFILE["state_file"]
XLSX_FILE         = PROFILE["xlsx"]


CHANNELS: list[str] = []
OCR_CHANNELS: set[str] = set()      # каналы со скриншотами: в комментарии строки стоит слово «ocr»
with open(PROFILE["channels_file"], "r", encoding="utf-8") as f:
    for line in f:
        name, _, comment = line.partition("#")
        name = name.strip().replace("@", "")
        if not name:
            continue
        CHANNELS.append(name)
        if re.search(r"\bocr\b", comment, re.I):
            OCR_CHANNELS.add(name.lower())
OCR_ALL      = "--ocr-all" in sys.argv          # распознавать скриншоты во всех каналах
RESCAN_DAYS  = int(sys.argv[sys.argv.index("--rescan-days") + 1]) if "--rescan-days" in sys.argv else 0   # перечитать N дней, игнорируя state
OCR_MIN_TEXT = 300                              # если подпись длиннее — картинка, скорее всего, декоративная

KEYWORDS = PROFILE["keywords"]

STACK_KEYWORDS = [
    "python", "sql", "postgresql", "mysql", "clickhouse", "airflow",
    "spark", "hadoop", "dbt", "snowflake", "bigquery", "redshift",
    "tableau", "power bi", "looker", "pandas", "numpy", "scikit-learn",
    "tensorflow", "pytorch", "aws", "gcp", "azure", "docker", "kubernetes",
    # AI / LLM-стек
    "langchain", "langgraph", "llamaindex", "openai", "anthropic", "claude", "gpt", "gemini", "llm", "rag",
    "pgvector", "qdrant", "pinecone", "weaviate", "hugging face", "transformers", "vllm", "langfuse", "langsmith",
    "mlflow", "fastapi", "n8n",
    # HR-стек
    "huntflow", "headhunter", "hh.ru", "linkedin", "amazinghiring", "e-staff", "potok",
    "boolean", "x-ray", "notion", "jira", "1c", "1с", "sap hr", "workday",
]

# Признаки поста-вакансии и поста-НЕ-вакансии для режима без Claude
VACANCY_SIGNALS = re.compile(
    r"вакансия|ищем|ищу в команду|требуется|нужен|нужна|в команду|открыта позиция|"
    r"обязанности|требования|условия|зп|з/п|оклад|зарплат|вилка|hiring|we are looking|we're looking|"
    r"looking for|join our team|responsibilities|requirements|salary|"
    r"full[- ]time|applicants|job description|role description|about the role|apply now|we're hiring|we are hiring",
    re.I,
)
# строки-рубрики агрегаторов (jobs204 и т.п.): не заголовок вакансии
CATEGORY_LINE = re.compile(
    r"^\W*(?:data science(?: & analytics)?|data & analytics|analytics|web development|qa & testing|design|devops|"
    r"mobile(?: development)?|marketing|product management|backend|frontend|ai & ml|ai & machine learning|machine learning)\W*$", re.I)
# Сильные маркеры: пост точно не вакансия, где бы они ни стояли
NOT_VACANCY = re.compile(
    r"#резюме|#cv\b|ищу работу|рассматриваю предложения|открыт[а]? к предложениям|open to work|#opentowork|"
    r"looking for a job|looking for (?:a )?new (?:role|position|opportunit)|seeking (?:a )?(?:new )?(?:role|position)|"
    r"дайджест|подборк\w*[^\n]{0,40}ваканси|вакансии недели|топ-\d+ вакансий|прокси-интервью|"
    r"мошенн|фейков|ловушк|схем[аы] обман|голосован|поздравля|с праздником|"
    # реклама курсов, менторов, карьерных сервисов и контент каналов (не вакансии)
    r"ежедневн\w+ саммари|саммари дня|программ\w+ конференции|прожарк\w+ резюме|разбор\w* резюме|"
    r"стать (?:аналитиком|дата|data|специалистом)|помогаю (?:войти|попасть|выйти)|войти в (?:data|дату|аналитику|it|айти)\b|"
    r"сотни откликов|в ответ тишина|"
    r"(?:стать|войти|освоить|оффер|релокац|профессия|с нуля)[^\n]{0,60}за \d+[\s-]*(?:\d+\s*)?(?:недел|месяц)|"
    r"бесплатн\w+ (?:урок|вебинар|доступ|консультац|разбор|марафон|интенсив)|"
    r"подписывайся на (?:этот )?канал|кейс пользователя|"
    r"erid[^\n]{0,40}(?:курс|обучен|ментор|карьер|школ)|(?:курс|обучен|ментор|карьер|школ)[^\n]{0,80}erid",
    re.I,
)
# Слабые маркеры: реклама курсов/вебинаров, но слово «обучение» бывает и в бенефитах вакансии,
# поэтому смотрим только начало поста и требуем отсутствие явных признаков вакансии
WEAK_NOT_VACANCY = re.compile(r"курс|обучени|вебинар|интенсив|марафон|менторств|бесплатный урок|запись на|розыгрыш|опрос", re.I)
REMOTE_RE = re.compile(PROFILE.get("remote_regex", r"удал[её]н|remote|дистанц"), re.I)
RELEVANCE_RE = re.compile(PROFILE["relevance_regex"], re.I) if PROFILE.get("relevance_regex") else None
SKIP_RE      = re.compile(PROFILE["skip_regex"], re.I) if PROFILE.get("skip_regex") else None


# ── STATE ─────────────────────────────────────────────────────────────────────

def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {}


def save_state(state: dict):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


# ── HELPERS ───────────────────────────────────────────────────────────────────

def is_data_related(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in KEYWORDS)


def extract_salary(text: str) -> str:
    for pattern in [
        r"\$[\d\s,.]+(?:k|K)?(?:\s?[-–]\s?\$?[\d\s,.]+(?:k|K)?)?",
        r"€[\d\s,.]+(?:k|K)?(?:\s?[-–]\s?€?[\d\s,.]+(?:k|K)?)?",
        r"[\d\s,.]+(?:k|K)?\s?(?:USD|EUR|USDT|долларов|евро)",
        r"(?:от|до)\s?[\d\s,.]+\s?(?:\$|€|USD|EUR|USDT|₽|руб|тыс|р\.)",
        r"\d[\d\s]{3,}(?:\s?[-–—]\s?\d[\d\s]{3,})?\s?(?:₽|руб\.?|рублей|р\.|тыс\.?\s?руб|k|к)(?![а-я])",
    ]:
        m = re.search(pattern, text, re.IGNORECASE)
        if m and re.search(r"\d", m.group(0)):
            return m.group(0).strip()
    return ""


def extract_stack(text: str) -> str:
    lower = text.lower()
    return ", ".join(sorted({s for s in STACK_KEYWORDS if s in lower}))


def extract_apply_link(text: str) -> str:
    urls = re.findall(r"https?://[^\s\])}>\"']+", text)
    return urls[0].rstrip(".,)") if urls else ""


# слова, по которым ищется строка-заголовок; короткие токены вроде «llm» (title_roles_exclude) сюда не берём,
# иначе заголовком становится пункт требований «Глубокое понимание LLM»
ROLE_WORDS = [r.lower() for r in PROFILE.get("target_roles", []) if r.lower() not in set(PROFILE.get("title_roles_exclude", ()))] \
             or [k.lower() for k in KEYWORDS]


def clean_title_line(line: str) -> str:
    line = re.sub(r"\[\s*([^\]]+?)\s*\]\([^)]*\)", r"\1", line)      # [текст](url) → текст
    line = re.sub(r"https?://\S+", "", line)
    line = re.sub(r"[#*_•\-–—🔥📌✅🚀💼👉🧑‍💻🍿⚡️]+", " ", line)
    line = re.sub(r"^\s*\d+[.)]\s*", "", line)                          # "3. " в начале
    line = re.sub(r"^(?:(?:открыта\s+)?вакансия[:\s]+|(?:ищем|ищу|требуется|нужен|нужна)\s+)", "", line, flags=re.I)
    return re.sub(r"\s{2,}", " ", line).strip(" :;,")


def fallback_title(text: str) -> str:
    """Заголовок: короткая строка с названием роли, желательно из первых строк поста."""
    raw_lines = [l for l in text.split("\n") if l.strip()]
    raw_lines = [l for l in raw_lines if not re.match(r"^\s*(?:#\w+\s*)+$", l.replace("*", "").replace("_", ""))   # строка из одних хэштегов («**#вакансия**»)
                 and not re.match(r"^\s*(?:published|posted|опубликовано|дата)\b", l, re.I)
                 and not CATEGORY_LINE.match(l.replace("*", ""))                             # «📊 Data Science & Analytics»
                 and not re.match(r"^\s*[🏢📍🕒👥📝]", l)]                                    # поля карточки: компания, локация… (💼 часто = заголовок)
    lines = [clean_title_line(l) for l in raw_lines]
    lines = [l for l in lines if len(l) >= 3]
    # 1) короткая строка с ролью, не предложение
    for line in lines[:8]:
        if len(line) <= 90 and not line.endswith((".", "!", "?", ",")) and any(w in line.lower() for w in ROLE_WORDS):
            return line[:150]
    # 2) "ищем X" / "вакансия X" внутри текста
    m = re.search(r"(?:ищем|ищу|вакансия[:\s]|требуется|открыта позиция)\s+([^\n.!?,]{4,80})", text, re.I)
    if m:
        return clean_title_line(m.group(1))[:150]
    # 3) любая короткая строка с ролью
    for line in lines[:12]:
        if len(line) <= 90 and any(w in line.lower() for w in ROLE_WORDS):
            return line
    # 4) первая строка, обрезанная по слову
    if lines:
        first = lines[0]
        return first if len(first) <= 80 else first[:80].rsplit(" ", 1)[0] + "…"
    return ""


def extract_tg_contact(text: str, channel: str | None = None) -> str | None:
    """Telegram-контакт рекрутера: общая логика с responder (футер канала и юзернеймы каналов отбрасываются)."""
    import responder as _r                                  # lazy: responder импортирует profiles/hooks, но не vac_bot
    return _r.extract_telegram_username(text, channel)


DIGEST_RE = re.compile(r"^\W*\d+\s+ваканси|подборка ваканси|дайджест|вакансии недели|топ[- ]\d+ ваканси", re.I)


def is_digest(text: str) -> bool:
    """Подборка/дайджест: заголовок «N вакансий…» или ≥3 ссылок на отдельные посты."""
    return bool(DIGEST_RE.search(text[:200])) or len(re.findall(r"t\.me/\w+/\d+", text)) >= 3


def extract_company(text: str) -> str:
    m = re.search(r"🏢\s*([^\n|·]{2,60})", text) or re.search(r"(?:компания|company)\s*[:—-]\s*([^\n|·]{2,60})", text, re.I)
    return m.group(1).strip(" *_") if m else ""


def looks_like_vacancy(text: str) -> bool:
    """Оценка «похоже на вакансию» — используется только скриптами подбора каналов, не фильтром сканера."""
    signals = len(VACANCY_SIGNALS.findall(text))
    ok = signals >= 1 and not NOT_VACANCY.search(text) and not is_digest(text)
    if ok and WEAK_NOT_VACANCY.search(text[:250]) and signals < 3:
        ok = False
    return ok


def heuristic_analyze(text: str) -> dict:
    """Заголовок, компания, контакт по эвристикам. Фильтр «вакансия/не вакансия» отключён (решение Давида, 2026-11-18)."""
    return {
        "is_vacancy": True,
        "title": fallback_title(text),
        "company": extract_company(text),
        "tg_contact": extract_tg_contact(text),
    }


# ── ANALYZE ──────────────────────────────────────────────────────────────────
# Claude в сканере не используется (решение Давида 2026-11-18): только эвристики.

async def analyze(text: str, semaphore=None) -> dict:
    return heuristic_analyze(text)


# ── CHANNEL SCRAPER ───────────────────────────────────────────────────────────

async def scrape_channel(
    channel: str,
    client: TelegramClient,
    state: dict,
    first_run_since: datetime,
) -> tuple[list[dict], int]:
    """Returns (candidate_messages, max_seen_id)."""
    last_id  = 0 if RESCAN_DAYS else state.get(channel, {}).get("last_id", 0)
    max_seen = last_id
    candidates = []

    try:
        kwargs = dict(limit=500)
        if last_id:
            kwargs["min_id"] = last_id

        async for msg in client.iter_messages(channel, **kwargs):
            if msg.date.replace(tzinfo=None) < first_run_since:
                break                      # дальше только старее: посты старше MAX_AGE_DAYS не нужны
            text = msg.text or ""
            if msg.photo and len(text) < OCR_MIN_TEXT and (OCR_ALL or channel.lower() in OCR_CHANNELS):
                ocr_text = await ocr.ocr_message(client, msg)
                if ocr_text:
                    # текст со скрина — первым: подпись обычно только ссылка и хэштеги, заголовок берётся из первых строк
                    msg.text = (ocr_text + "\n\n— подпись к посту —\n" + text).strip()
                    text = msg.text
            if not text:
                continue
            max_seen = max(max_seen, msg.id)
            if is_data_related(text):
                candidates.append({"channel": channel, "msg": msg})

    except (UsernameInvalidError, UsernameNotOccupiedError, ValueError):
        print(f"  bad channel: @{channel}")
    except Exception as e:
        print(f"  error @{channel}: {e}")

    return candidates, max_seen


# ── MAIN ──────────────────────────────────────────────────────────────────────

async def main():
    print(f"Профиль: {PROFILE['label']}  ({len(CHANNELS)} каналов → {os.path.basename(XLSX_FILE)})")
    client = TelegramClient(PROFILE["scan_session"], API_ID, API_HASH)
    await client.start()

    state          = load_state()
    first_run_since = datetime.now() - timedelta(days=RESCAN_DAYS or PROFILE.get("max_age_days", 30))
    if RESCAN_DAYS:
        print(f"Режим --rescan-days {RESCAN_DAYS}: state игнорируется, перечитываю все посты за {RESCAN_DAYS} дн.")
    run_id         = datetime.now().strftime("%Y-%m-%d %H:%M")   # метка прогона: responder берёт только последний
    semaphore      = None

    # 1. Fetch candidates from all channels in parallel
    print(f"Scanning {len(CHANNELS)} channels in parallel...")
    tasks = [
        scrape_channel(ch, client, state, first_run_since)
        for ch in CHANNELS
    ]
    results = await asyncio.gather(*tasks)

    # Collect all candidates and update max_seen per channel
    all_candidates = []
    for channel, (candidates, max_seen) in zip(CHANNELS, results):
        all_candidates.extend(candidates)
        if max_seen > state.get(channel, {}).get("last_id", 0):
            state[channel] = {"last_id": max_seen}

    if PROFILE.get("require_remote"):
        before = len(all_candidates)
        all_candidates = [c for c in all_candidates if REMOTE_RE.search(c["msg"].text)]
        print(f"Только удалёнка: {before} → {len(all_candidates)}")

    print(f"Pre-filter passed: {len(all_candidates)} messages → разбор заголовков/контактов...")

    # 2. Analyze all candidates (Claude or heuristics)
    async def process(item: dict) -> dict | None:
        msg     = item["msg"]
        channel = item["channel"]
        analysis = await analyze(msg.text, semaphore)


        title      = (analysis.get("title") or "").strip() or fallback_title(msg.text)
        is_card = bool(re.search(r"^\s*🏢", msg.text, re.M))      # карточка LinkedIn-агрегатора: рубрика в теле всегда «Data Science…»
        if RELEVANCE_RE and not (RELEVANCE_RE.search(title) or (not is_card and RELEVANCE_RE.search(msg.text))):
            return None                      # вакансия есть, но роль не из нашего профиля
        if SKIP_RE and SKIP_RE.search(title):
            return None                      # исключённая роль (например, Data Engineer)
        company    = (analysis.get("company") or "").strip()
        tg_contact = analysis.get("tg_contact") or extract_tg_contact(msg.text) or ""

        print(f"  OK  [{channel}] {title[:50]}")
        return {
            "posted_at":    msg.date.strftime("%Y-%m-%d %H:%M"),
            "title":        title[:150],
            "company":      company,
            "salary":       extract_salary(msg.text),
            "stack":        extract_stack(msg.text),
            "tg_contact":   tg_contact,
            "apply_link":   extract_apply_link(msg.text),
            "post_link":    f"https://t.me/{channel}/{msg.id}",
            "channel":      channel,
            "parsed_at":    datetime.now().strftime("%Y-%m-%d %H:%M"),
            "run_id":       run_id,
            "applied_at":   "",
            "contact_used": "",
            "raw_text":     msg.text[:4000],
        }

    analyzed = await asyncio.gather(*[process(c) for c in all_candidates])
    vacancies = [v for v in analyzed if v is not None]

    save_state(state)

    # 3. Merge & save
    new_df = pd.DataFrame(vacancies)

    if os.path.exists(XLSX_FILE):
        old_df = pd.read_excel(XLSX_FILE)
        if "link" in old_df.columns and "post_link" not in old_df.columns:
            old_df.rename(columns={"link": "post_link", "vacancy": "title"}, inplace=True)
        df = pd.concat([old_df, new_df], ignore_index=True)
    else:
        df = new_df

    if len(df):
        if "run_id" not in df.columns:
            df["run_id"] = ""
        df["run_id"] = df["run_id"].fillna("").astype(str).replace("nan", "")
        df.loc[df["run_id"] == "", "run_id"] = df["parsed_at"].astype(str)   # старые строки: прогон = parsed_at
        df.drop_duplicates(subset=["post_link"], inplace=True)
        # один и тот же пост в нескольких каналах (репосты HR[хаб] и т.п.)
        df["_txt"] = df["raw_text"].astype(str).str.lower().str.replace(r"\W+", "", regex=True).str[:300]
        df = df.sort_values("applied_at", ascending=False, na_position="last")   # строки с откликом первыми
        applied_mask = df["applied_at"].astype(str).str.strip().ne("") & df["applied_at"].astype(str).ne("nan")
        df = df[applied_mask | (df["_txt"] == "") | ~df.duplicated("_txt", keep="first")].drop(columns="_txt")
        # в файле — самые свежие посты сверху (сортировка по откликам выше нужна только для дедупа)
        df = df.sort_values(["posted_at", "run_id"], ascending=False, kind="stable").reset_index(drop=True)
    df.to_excel(XLSX_FILE, index=False)

    print(f"\nНовых вакансий: {len(new_df)} | Всего уникальных: {len(df)}")

    # xlsx в «Избранное» владельца scan-сессии (профили Давида)
    if PROFILE.get("send_xlsx_to_saved") and len(new_df):
        await client.send_file(
            "me",
            XLSX_FILE,
            caption=f"Новые вакансии: {len(new_df)}\nВсего уникальных: {len(df)}",
        )
    await client.disconnect()



if __name__ == "__main__":
    asyncio.run(main())
