"""
Поиск и проверка Telegram-каналов с вакансиями для профиля (--profile pa | ai | hr).

  python find_channels.py --profile ai                 # second_session, добрать profiles/ai_engineer/channels.txt до 200 каналов
  python find_channels.py --profile pa --target 250 --session job_parser_session
  python find_channels.py --profile pa --rescore       # перепроверить уже известные каналы

Этапы: 1) кандидаты — глобальный поиск Telegram по запросам профиля (channel_queries) + упоминания @каналов
и t.me/ссылок в постах уже известных каналов; 2) оценка — живость (пост ≤14 дней), подписчики ≥300, доля вакансий
среди последних 40 постов, число вакансий нужной роли (channel_role_regex профиля); 3) запись channels.txt профиля.
Оценки копятся в profiles/<dir>/channel_scores.json, кандидаты в channel_candidates.json; повторный запуск
продолжает с места остановки.
"""
import argparse, asyncio, json, os, re, sys, time
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.errors import FloodWaitError, UsernameInvalidError, UsernameNotOccupiedError, ChannelPrivateError
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.types import Channel

from profiles import get_profile

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env"))
PROFILE = get_profile()
CHANNELS_FILE = PROFILE["channels_file"]
SCORES_FILE = PROFILE["channel_scores"]
CAND_FILE = PROFILE["channel_candidates"]   # упоминания из постов, чтобы не собирать заново

QUERIES = PROFILE.get("channel_queries") or [
    "data analyst вакансии", "вакансии аналитик данных", "аналитик вакансии", "data science jobs", "data scientist jobs",
    "data jobs", "вакансии data", "ds вакансии", "аналитика вакансии", "продуктовый аналитик вакансии", "bi вакансии",
    "sql вакансии", "python вакансии", "вакансии it удаленно", "it вакансии", "remote jobs", "remote it jobs",
    "работа аналитик", "работа it", "it работа", "вакансии стартап", "вакансии релокация", "jobs relocation",
    "analytics jobs", "ai jobs", "ml jobs", "ds jobs", "data careers", "вакансии финтех", "вакансии продукт",
    "job it", "jobs it", "it jobs", "вакансии разработка", "вакансии python", "вакансии sql", "data analytics",
    "аналитик данных", "data analyst", "data scientist", "data science", "hh вакансии", "вакансии дата",
    "вакансии удаленка", "удаленная работа it", "работа удаленно", "freelance data", "jobs ukraine it", "jobs kazakhstan it",
    "вакансии казахстан it", "вакансии беларусь it", "вакансии узбекистан it", "it jobs europe", "jobs cyprus it",
    "вакансии кипр", "вакансии грузия it", "вакансии армения it", "вакансии сербия", "it jobs portugal", "it jobs germany",
    "вакансии gamedev", "вакансии igaming", "вакансии crypto", "web3 jobs", "вакансии маркетинг аналитик", "junior data",
    "junior аналитик", "стажировка аналитик", "вакансии junior", "job board", "карьера data", "data community вакансии",
]
VACANCY_RE = re.compile(
    r"вакансия|ищем|ищу в команду|требуется|нужен|нужна|в команду|открыта позиция|обязанности|требования|условия|"
    r"зп|з/п|оклад|зарплат|вилка|hiring|we are looking|we're looking|looking for|join our team|responsibilities|requirements|salary", re.I)
NOT_VACANCY_RE = re.compile(
    r"#резюме|#cv\b|ищу работу|рассматриваю предложения|открыт[а]? к предложениям|open to work|#opentowork|looking for a job|"
    r"дайджест|подборк|вакансии недели|курс|вебинар|интенсив|марафон|розыгрыш|опрос|голосован", re.I)
# «вакансия нужной роли» для оценки канала: регулярка профиля (channel_role_regex), иначе relevance_regex
DADS_RE = re.compile(PROFILE.get("channel_role_regex") or PROFILE["relevance_regex"], re.I)
MENTION_RE = re.compile(r"(?:t\.me/|@)([A-Za-z][A-Za-z0-9_]{4,31})\b")
BAD_USERNAMES = {"gmail", "mail", "yandex", "bk", "inbox", "icloud", "outlook", "hotmail", "proton", "protonmail", "joinchat"}


EXISTING_NOTES: dict[str, str] = {}      # username -> исходный комментарий строки (ручные заметки, пометка «ocr»)


def load_channels() -> list[str]:
    out = []
    with open(CHANNELS_FILE, encoding="utf-8") as f:
        for line in f:
            name, _, comment = line.partition("#")
            name = name.strip().replace("@", "")
            if name:
                out.append(name)
                EXISTING_NOTES[name.lower()] = comment.strip()
    return out


def load_scores() -> dict:
    return json.load(open(SCORES_FILE, encoding="utf-8")) if os.path.exists(SCORES_FILE) else {}


def save_scores(s: dict):
    json.dump(s, open(SCORES_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


# Прямой контакт в посте: @username (не сам канал, не бот, не футер канала) или email
CONTACT_TG_RE = re.compile(r"(?<![\w/.])@([A-Za-z][A-Za-z0-9_]{4,31})\b|t\.me/([A-Za-z][A-Za-z0-9_]{4,31})(?![\w/])")
CONTACT_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
RESUME_RE = re.compile(r"#\s*(?:резюме|resume|cv|opentowork|ищуработу)(?![a-zа-яё])|ожидани\w* по (?:зарплате|зп)|\bобо мне\b", re.I)


def contact_stats(texts: list[str], own: str) -> tuple[list[bool], set[str]]:
    """Для каждого поста: есть ли прямой контакт. Юзернеймы, встречающиеся в ≥60% постов, считаем футером канала."""
    per_post = []
    for t in texts:
        us = {(m.group(1) or m.group(2)).lower() for m in CONTACT_TG_RE.finditer(t)}
        per_post.append(us)
    freq: dict[str, int] = {}
    for us in per_post:
        for u in us:
            freq[u] = freq.get(u, 0) + 1
    footer = {u for u, n in freq.items() if n >= max(3, 0.6 * len(texts))} | {own.lower()}
    out = []
    for t, us in zip(texts, per_post):
        real = [u for u in us if u not in footer and not u.endswith("bot")]
        out.append(bool(real) or bool(CONTACT_EMAIL_RE.search(t)))
    return out, footer


def tier(sc: dict) -> int:
    """0 — не подходит; 1 — живой канал с DA/DS-вакансиями; 2 — живой крупный IT-канал с вакансиями без DA/DS в последних 40 постах."""
    if not sc.get("ok") or not sc.get("alive") or sc.get("subs", 0) < 300:
        return 0
    if sc.get("dads", 0) >= 3 or (sc.get("dads", 0) >= 1 and sc.get("vac", 0) >= 0.25):
        return 1
    if sc.get("vac", 0) >= 0.4 and sc.get("subs", 0) >= 3000:
        return 2
    return 0


def good(sc: dict) -> bool:
    return tier(sc) == 1


async def score_channel(client, entity, username: str) -> dict:
    sc = {"ok": False, "username": username, "checked": datetime.now().strftime("%Y-%m-%d")}
    if not isinstance(entity, Channel) or not entity.broadcast:
        sc["why"] = "not a channel"
        return sc
    sc["title"] = entity.title
    try:
        full = await asyncio.wait_for(client(GetFullChannelRequest(entity)), 25)
        sc["subs"] = full.full_chat.participants_count or 0
    except FloodWaitError:
        raise
    except Exception as e:
        sc["why"] = f"full: {type(e).__name__}"
        return sc
    msgs = await asyncio.wait_for(client.get_messages(entity, limit=40), 30)
    texts = [m.text for m in msgs if m.text]
    if not msgs:
        sc["why"] = "no posts"
        return sc
    last = max(m.date for m in msgs)
    sc["alive"] = last >= datetime.now(timezone.utc) - timedelta(days=14)
    sc["last_post"] = last.strftime("%Y-%m-%d")
    vac = [t for t in texts if VACANCY_RE.search(t) and not NOT_VACANCY_RE.search(t) and not RESUME_RE.search(t)]
    sc["vac"] = round(len(vac) / len(texts), 2) if texts else 0
    sc["dads"] = sum(1 for t in vac if DADS_RE.search(t))
    sc["posts"] = len(texts)
    has, _ = contact_stats(vac, username)
    sc["contact"] = round(sum(has) / len(vac), 2) if vac else 0        # доля вакансий с прямым контактом (@ или email)
    sc["dads_contact"] = sum(1 for t, h in zip(vac, has) if h and DADS_RE.search(t))   # вакансий нужной роли с контактом
    sc["ok"] = True
    return sc


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--profile", default=None, help="pa | ai | hr (читается в profiles.get_profile)")
    p.add_argument("--session", default="second_session", help="файл сессии в sessions/")
    p.add_argument("--target", type=int, default=200)
    p.add_argument("--rescore", action="store_true")
    p.add_argument("--max-resolves", type=int, default=150, help="лимит сетевых резолвов username за запуск (защита от FloodWait)")
    p.add_argument("--skip-search", action="store_true", help="не делать глобальный поиск")
    p.add_argument("--skip-mentions", action="store_true", help="взять упоминания из channel_candidates.json")
    a = p.parse_args()

    client = TelegramClient(os.path.join(BASE, "sessions", a.session), int(os.getenv("TG_API_ID")), os.getenv("TG_API_HASH"))
    await client.start()
    me = await client.get_me()
    print(f"Профиль: {PROFILE['label']} → {CHANNELS_FILE}\nАккаунт: {me.first_name} @{me.username}", flush=True)

    scores = load_scores()
    existing = load_channels()
    entities: dict[str, Channel] = {}       # username -> entity (без резолва)

    # ── 1. кандидаты из глобального поиска ───────────────────────────────────
    print(f"Поиск по {len(QUERIES)} запросам…", flush=True)
    for q in ([] if a.skip_search else QUERIES):
        try:
            res = await asyncio.wait_for(client(SearchRequest(q=q, limit=50)), 25)
        except FloodWaitError as e:
            print(f"  flood {e.seconds}s на поиске, жду", flush=True); await asyncio.sleep(e.seconds + 1); continue
        except Exception as e:
            print(f"  поиск «{q}»: {type(e).__name__}", flush=True); continue
        for ch in res.chats:
            if isinstance(ch, Channel) and ch.broadcast and ch.username:
                entities.setdefault(ch.username.lower(), ch)
        await asyncio.sleep(1.2)
    print(f"  кандидатов из поиска: {len(entities)}", flush=True)

    # ── 2. упоминания в постах известных хороших каналов ─────────────────────
    mentioned: dict[str, int] = json.load(open(CAND_FILE, encoding="utf-8")) if os.path.exists(CAND_FILE) else {}
    for u in ([] if a.skip_mentions and mentioned else existing[:120]):
        try:
            ent = entities.get(u.lower()) or await asyncio.wait_for(client.get_input_entity(u), 20)
            async for m in client.iter_messages(ent, limit=150):
                for h in MENTION_RE.findall(m.text or ""):
                    h = h.lower()
                    if h not in BAD_USERNAMES:
                        mentioned[h] = mentioned.get(h, 0) + 1
        except FloodWaitError as e:
            print(f"  flood {e.seconds}s, жду", flush=True); await asyncio.sleep(e.seconds + 1)
        except Exception:
            pass
        await asyncio.sleep(0.7)
    json.dump(mentioned, open(CAND_FILE, "w", encoding="utf-8"), ensure_ascii=False)
    print(f"  упоминаний уникальных: {len(mentioned)}", flush=True)

    # ── 3. очередь на оценку ──────────────────────────────────────────────────
    known = {u.lower() for u in existing}
    queue = []
    for u in existing:                                   # сначала перепроверить свои (особенно «не проверен»)
        if a.rescore or u.lower() not in scores:
            queue.append(u.lower())
    for u in entities:                                   # потом из поиска (резолв не нужен)
        if u not in known and (a.rescore or u not in scores):
            queue.append(u)
    for u, _ in sorted(mentioned.items(), key=lambda x: -x[1]):   # потом упоминания, по частоте
        if u not in known and u not in entities and (a.rescore or u not in scores):
            queue.append(u)
    print(f"На оценку: {len(queue)} каналов", flush=True)

    resolves = 0
    t0 = time.time()
    for i, u in enumerate(queue, 1):
        ent = entities.get(u)
        try:
            if ent is None:
                cached = None
                try:
                    cached = client.session.get_input_entity(u)      # из кэша сессии, без запроса к Telegram
                except Exception:
                    cached = None
                if cached is None:
                    if resolves >= a.max_resolves:
                        continue
                    resolves += 1
                    await asyncio.sleep(2.5)
                ent = await asyncio.wait_for(client.get_entity(cached or u), 20)
            sc = await score_channel(client, ent, u)
        except FloodWaitError as e:
            if e.seconds > 900:
                print(f"  FloodWait {e.seconds}s — останавливаюсь, прогресс сохранён", flush=True)
                break
            print(f"  flood {e.seconds}s, жду", flush=True); await asyncio.sleep(e.seconds + 1); continue
        except (UsernameInvalidError, UsernameNotOccupiedError, ValueError):
            sc = {"ok": False, "why": "no such username"}
        except ChannelPrivateError:
            sc = {"ok": False, "why": "private"}
        except asyncio.TimeoutError:
            sc = {"ok": False, "why": "timeout"}
        except Exception as e:
            sc = {"ok": False, "why": f"{type(e).__name__}"}
        scores[u] = sc
        if i % 10 == 0 or good(sc):
            mark = "✓" if good(sc) else " "
            print(f"  {i}/{len(queue)} {mark} @{u}: {sc.get('why') or f'subs={sc.get('subs')} vac={sc.get('vac')} dads={sc.get('dads')} contact={sc.get('contact')} last={sc.get('last_post')}'}  [{int(time.time()-t0)}s]", flush=True)
            save_scores(scores)
        await asyncio.sleep(1.5)
    save_scores(scores)

    # ── 4. channels.txt ───────────────────────────────────────────────────────
    keep_old = list(existing)                            # уже подключённые каналы не трогаем (часть добавлена вручную, с пометкой ocr)
    dropped = [u for u in existing if u not in keep_old]
    # сначала каналы, где вакансии нужной роли идут с прямым контактом (туда отвечает responder), потом по числу таких вакансий
    t1 = sorted((u for u, s in scores.items() if tier(s) == 1 and u not in known),
                key=lambda u: (-scores[u].get("dads_contact", 0), -scores[u]["dads"], -scores[u]["subs"]))
    t2 = sorted((u for u, s in scores.items() if tier(s) == 2 and u not in known), key=lambda u: -scores[u]["subs"])
    new = (t1 + t2)[:max(0, a.target - len(keep_old))]
    final = keep_old + new
    print(f"Уровень 1 (DA/DS): новых {len(t1)}; уровень 2 (общие IT-вакансии): новых {len(t2)}")
    rich = [u for u in t1 if scores[u].get("dads_contact", 0) >= 2]
    print(f"Из них с прямыми контактами в вакансиях нужной роли (≥2 из 40 постов): {len(rich)}: " + ", ".join("@" + u for u in rich[:40]))
    with open(CHANNELS_FILE, "w", encoding="utf-8") as f:
        f.write(f"# ── Профиль {PROFILE['name_key']}, обновлено {datetime.now():%Y-%m-%d}: живые (пост ≤14 дней), ≥300 подписчиков, ≥40% постов — вакансии, есть вакансии нужной роли ──\n")
        f.write("# формат: username   # подписчики, доля вакансий (vac), число вакансий нужной роли (dads) в последних 40 постах; слово `ocr` включает OCR скриншотов\n\n")
        for u in final:
            s = scores.get(u.lower(), {})
            note = f"{s.get('subs',0)//1000}k, vac={s.get('vac')}, dads={s.get('dads')}, contact={s.get('contact', '?')}, tier={tier(s)}" if s.get("ok") else "не проверен"
            old_note = EXISTING_NOTES.get(u.lower(), "")
            if old_note and ("ocr" in old_note.lower() or "vac=" not in old_note):
                note = old_note                          # ручной комментарий / пометка ocr важнее автооценки
            f.write(f"{u:<28}# {note}\n")
    print(f"\nchannels.txt: {len(final)} каналов (старых {len(keep_old)}, новых {len(final)-len(keep_old)}, убрано мёртвых/слабых {len(dropped)})")
    if dropped:
        print("  убраны:", ", ".join(dropped))
    print(f"Подходящих, но не вошедших в лимит: {max(0, len(t1) + len(t2) - len(new))}")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
