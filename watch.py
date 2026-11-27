"""
Наблюдатель: ловит новые вакансии почти сразу после публикации и присылает в «Избранное» (Saved Messages)
карточку с контактом и готовым черновиком отклика.

  python watch.py [--profile pa|ai]    # первый запуск спросит телефон и код: у наблюдателя своя сессия sessions/watch_session
  python watch.py --approve            # ответ «+» на карточку в Избранном = отправить черновик (с PDF) этому контакту
  python watch.py --poll 5             # опрашивать неподписанные каналы каждые 5 минут (по умолчанию 10)
  python watch.py --join-core          # подписаться на каналы из profiles/<dir>/channels_core.txt: по ним посты приходят мгновенно
  python watch.py --once --dry         # один проход опроса, только печать (проверка без записи и без уведомлений)
  python watch.py --session NAME       # другая сессия (по умолчанию watch_session)
  python watch.py --warm-from NAME     # откуда скопировать кэш каналов при старте (по умолчанию job_parser_session, тот же аккаунт)
  python watch.py --no-warm            # не копировать кэш
  python watch.py --max-resolves 120   # лимит резолвов @username за запуск для каналов, которых нет в кэше

Как работает:
  • подписанные каналы из channels.txt — событие NewMessage, реакция за секунды;
  • остальные — опрос iter_messages(min_id=last_id) раз в --poll минут, состояние в profiles/<dir>/watch_state.json
    (при первом запуске берётся из state.json профиля, чтобы не перечитывать историю);
  • разбор поста тот же, что в vac_bot.py (prefilter → заголовок/контакт → роль профиля), строка пишется в таблицу
    с run_id = время обнаружения, так что `DRY_RUN=false python responder.py --since-hours 3` подхватит её как обычно;
  • «горячая» вакансия = роль из профиля + есть контакт + не «только РФ / офис без удалёнки» (hooks.is_rf_or_office);
    по ней уходит карточка в Избранное и macOS-уведомление, остальное просто ложится в таблицу;
  • --approve: ответ «+», «ок», «да», «send» на карточку → отправка черновика этому контакту от аккаунта наблюдателя
    и отметка applied_at в таблице. Без флага наблюдатель ничего никому не пишет.
  • WATCH_BOT_TOKEN в .env: карточки приходят от Telegram-бота в личку (со звуком, в отличие от Избранного) с кнопками
    «Отправить» / «Пропустить»; бот слушается только владельца аккаунта наблюдателя. Нажми Start у бота один раз.
    Ожидающие карточки хранятся в profiles/<dir>/watch_pending.json и переживают перезапуск. Без токена — Избранное.
    Проверка без ожидания вакансии: /test в чате с ботом или `kill -USR1 <pid>` → тестовая карточка, кнопка ничего не шлёт.
  • Подходящие посты без контакта тоже приходят карточкой «📎» со ссылкой на отклик, кнопкой «📝 Заполнить форму» (apply_web.py
    открывает на этом Mac браузер с заполненной формой, Submit нажимаешь сам) и кнопкой «Откликнулся» (ставит applied
    в таблице); отключить: --no-link-cards. /digest [часов] [hot] в чате с ботом → карточки по всем подходящим постам за N часов (hot — только с контактом).
Лимиты Telegram:
  • резолв @username (contacts.ResolveUsername) ограничен ~200 запросами за несколько часов на аккаунт, дальше FloodWait
    на часы. Поэтому при старте кэш сущностей копируется из сессии --warm-from (access_hash одинаков внутри одного
    аккаунта), а каналы, которых нет в кэше, резолвятся по одному с паузой и лимитом --max-resolves; до резолва канал
    не опрашивается;
  • первый FloodWait останавливает весь опрос до конца ожидания (а не каждый канал по отдельности), события по
    подписанным каналам при этом продолжают приходить.
Остановить: Ctrl+C или `pkill -f watch.py`.
"""
import asyncio
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env"))

import vac_bot as v          # noqa: E402  (каналы, OCR-список, разбор поста, relevance/skip-регулярки профиля)
import responder as r        # noqa: E402  (роль профиля, извлечение контакта, отправка с PDF, статус чата)
import hooks                 # noqa: E402
import ocr                   # noqa: E402
from telethon import TelegramClient, events  # noqa: E402
from telethon.tl.functions.channels import JoinChannelRequest  # noqa: E402
from telethon.errors import FloodWaitError  # noqa: E402
from telethon.tl.types import InputPeerChannel  # noqa: E402

PROFILE      = v.PROFILE
XLSX_FILE    = v.XLSX_FILE
STATE_FILE   = PROFILE["watch_state_file"]
CORE_FILE    = PROFILE["core_channels_file"]
RESP_LOCK    = os.path.join(BASE, ".responder.lock")
WATCH_LOCK   = os.path.join(BASE, ".watch.lock")

ARGS         = sys.argv
POLL_MIN     = int(ARGS[ARGS.index("--poll") + 1]) if "--poll" in ARGS else 10
APPROVE      = "--approve" in ARGS
ONCE         = "--once" in ARGS
DRY          = "--dry" in ARGS
LINK_CARDS   = "--no-link-cards" not in ARGS   # карточки и по подходящим постам без контакта (ссылка на сайт + «Откликнулся»)
JOIN_CORE    = "--join-core" in ARGS
# сессия наблюдателя: --session NAME, иначе профильная (watch_session), иначе sessions/watch_session (аккаунт Давида)
SESSION      = os.path.join(BASE, "sessions", ARGS[ARGS.index("--session") + 1]) if "--session" in ARGS else (PROFILE.get("watch_session") or os.path.join(BASE, "sessions", "watch_session"))
# откуда копировать кэш каналов: только сессия ТОГО ЖЕ аккаунта (access_hash разный у разных аккаунтов); у профиля может быть None
_WARM_DEFAULT = PROFILE.get("warm_from", "job_parser_session")
WARM_FROM    = None if "--no-warm" in ARGS or not (_WARM_DEFAULT or "--warm-from" in ARGS) else \
               os.path.join(BASE, "sessions", ARGS[ARGS.index("--warm-from") + 1] if "--warm-from" in ARGS else _WARM_DEFAULT)
MAX_RESOLVES = int(ARGS[ARGS.index("--max-resolves") + 1]) if "--max-resolves" in ARGS else 120
RESOLVE_PAUSE = 3.5                 # сек между резолвами @username
APPROVE_RE   = re.compile(r"^\s*(\+|ок|ok|да|send|го|go)\s*$", re.I)

pending: dict[int, dict] = {}      # id карточки в Избранном -> строка вакансии (для --approve)

# ── Telegram-бот для карточек (Bot API по HTTP, без отдельной MTProto-сессии) ──
# токен бота: у профиля другого человека свой (bot_env = "PO" → WATCH_BOT_TOKEN_PO); два наблюдателя на одном боте работать не могут
BOT_TOKEN    = os.getenv("WATCH_BOT_TOKEN" + (("_" + PROFILE["bot_env"]) if PROFILE.get("bot_env") else ""), "").strip()
BOT_API      = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""
BOT_ME       = 0                   # id аккаунта наблюдателя: бот принимает команды только от него
BOT_OWNER    = 0                   # = BOT_ME, когда бот может писать владельцу (после Start)
PENDING_FILE = os.path.join(PROFILE["dir"], "watch_pending.json")
bot_pending: dict[int, dict] = {}  # id сообщения бота -> {"row", "kind", "contact", "draft"}


def _bot_call(method: str, **params):
    try:
        data = requests.post(f"{BOT_API}/{method}", json=params, timeout=40).json()
    except Exception as e:
        print(f"  bot.{method}: {type(e).__name__}: {str(e)[:80]}")
        return None
    if not data.get("ok"):
        print(f"  bot.{method}: {data.get('description')}")
        return None
    return data["result"]


async def bot(method: str, **params):
    return await asyncio.to_thread(_bot_call, method, **params)


def load_pending():
    if os.path.exists(PENDING_FILE):
        try:
            bot_pending.update({int(k): v for k, v in json.load(open(PENDING_FILE, encoding="utf-8")).items()})
            for v in bot_pending.values():
                v.pop("busy", None)
        except Exception as e:
            print(f"watch_pending.json не прочитан: {e}")


def save_pending():
    json.dump(bot_pending, open(PENDING_FILE, "w", encoding="utf-8"), ensure_ascii=False)


BOT_KEYBOARD = {"inline_keyboard": [[{"text": "✅ Отправить", "callback_data": "send"},
                                     {"text": "⏭ Пропустить", "callback_data": "skip"}]]}
LINK_KEYBOARD = {"inline_keyboard": [[{"text": "✅ Откликнулся", "callback_data": "done"},
                                      {"text": "⏭ Пропустить", "callback_data": "skip"}]]}
FILL_KEYBOARD = {"inline_keyboard": [[{"text": "📝 Заполнить форму", "callback_data": "fill"}],
                                     [{"text": "✅ Откликнулся", "callback_data": "done"},
                                      {"text": "⏭ Пропустить", "callback_data": "skip"}]]}
FILLABLE_RE = re.compile(r"https?://(?!t\.me/)", re.I)    # любая внешняя ссылка: apply_web.py сам скажет, если формы нет
# Вакансия «удалёнка из Грузии / Кипра / СНГ» без упоминания Австрии/ЕС → в форму идёт второй набор гео (alt_geo в applicant.yaml)
ALT_GEO_RE = re.compile(r"грузи|georgia|tbilisi|тбилиси|кипр|cyprus|limassol|лимасол|серби|serbia|армени|armenia|yerevan|ереван|"
                        r"казахстан|kazakhstan|узбекистан|uzbekistan|\bснг\b|\bcis\b|montenegro|черногори|турци|turkey", re.I)
EU_GEO_RE = re.compile(r"австри|austria|vienna|\bвена\b|европ|europe|\beu\b|\bес\b|герман|german|нидерланд|netherlands|польш|poland|португал|portugal|испан|spain", re.I)


def fill_form_in_browser(item: dict) -> str:
    """Открыть на этом Mac окно браузера с заполненной формой (apply_web.py --headed), не дожидаясь результата."""
    row = item["row"]
    url = item["contact"]
    if not FILLABLE_RE.match(url or ""):
        return "✗ у карточки нет внешней ссылки на форму"
    log = open(os.path.join(BASE, "apply_web.log"), "a", encoding="utf-8")
    log.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {row['title'][:60]} → {url}\n"); log.flush()
    text = row.get("raw_text", "")
    geo = "alt" if ALT_GEO_RE.search(text) and not EU_GEO_RE.search(text) else "default"
    subprocess.Popen([sys.executable, os.path.join(BASE, "apply_web.py"), url, "--profile", PROFILE["name_key"], "--headed", "--geo", geo,
                      "--title", hooks.clean_title(row["title"]), "--company", row.get("company") or ""],
                     cwd=BASE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    return "📝 открываю браузер с заполненной формой" + (" (гео: Tbilisi, Georgia)" if geo == "alt" else "") + ": проверь, нажми Submit, потом «Откликнулся»"


# ── лимиты Telegram и кэш сущностей ────────────────────────────────────────────

FLOOD_UNTIL = 0.0                   # time.time(), до которого Telegram просит не слать запросы (FloodWait)


def note_flood(seconds: int, where: str):
    global FLOOD_UNTIL
    until = time.time() + seconds
    if until > FLOOD_UNTIL + 5:
        FLOOD_UNTIL = until
        print(f"  FloodWait {seconds}s ({where}): опрос остановлен до {datetime.fromtimestamp(until):%H:%M}, "
              f"подписанные каналы продолжают приходить событиями")


def flood_active() -> bool:
    return time.time() < FLOOD_UNTIL


def import_entity_cache(src_session: str, dst_session: str) -> int:
    """Копирует кэш сущностей (id, access_hash, username) из другой сессии ТОГО ЖЕ аккаунта.
    access_hash привязан к аккаунту: для чужого аккаунта хэши не подойдут. Вызывать до подключения клиента."""
    src, dst = src_session + ".session", dst_session + ".session"
    if not os.path.exists(src) or not os.path.exists(dst) or os.path.abspath(src) == os.path.abspath(dst):
        return 0
    try:
        con = sqlite3.connect(dst)
        con.execute("ATTACH DATABASE ? AS src", (src,))
        before = con.execute("SELECT count(*) FROM entities").fetchone()[0]
        con.execute("INSERT OR IGNORE INTO entities(id, hash, username, phone, name, date) "
                    "SELECT id, hash, username, phone, name, date FROM src.entities WHERE id < 0")   # id<0: каналы и чаты
        con.commit()
        after = con.execute("SELECT count(*) FROM entities").fetchone()[0]
        con.close()
        return after - before
    except sqlite3.Error as e:
        print(f"  кэш из {os.path.basename(src)} не скопирован: {e}")
        return 0


ENTITY: dict[str, object] = {}      # username -> InputPeerChannel: чтение по нему не требует резолва @username


def is_cached(client, username: str) -> bool:
    """Есть ли канал в кэше (памяти процесса или сессии): тогда чтение не требует резолва @username."""
    if username in ENTITY:
        return True
    try:
        ENTITY[username] = client.session.get_input_entity(username)
        return True
    except Exception:
        return False


ENTITY_FILE = os.path.join(PROFILE["dir"], "watch_entities.json")   # username -> {id, hash}: резолвы, которых нет в сессии


def load_entities():
    """Каналы с коллекционными (fragment) юзернеймами: у них поле username пустое, Telethon такую строку в сессии
    не сохраняет и резолвил бы канал при каждом опросе. Поэтому их резолвы лежат в своём json."""
    if not os.path.exists(ENTITY_FILE):
        return
    try:
        for u, d in json.load(open(ENTITY_FILE, encoding="utf-8")).items():
            ENTITY[u] = InputPeerChannel(d["id"], d["hash"])
    except Exception as e:
        print(f"  {os.path.basename(ENTITY_FILE)} не прочитан: {type(e).__name__}")


def remember_entity(client, username: str, peer):
    ENTITY[username] = peer
    if not isinstance(peer, InputPeerChannel):
        return
    try:
        data = json.load(open(ENTITY_FILE, encoding="utf-8")) if os.path.exists(ENTITY_FILE) else {}
        data[username] = {"id": peer.channel_id, "hash": peer.access_hash}
        json.dump(data, open(ENTITY_FILE, "w", encoding="utf-8"), indent=1)
    except Exception as e:
        print(f"  @{username}: резолв не сохранён ({type(e).__name__})")


async def warm_resolve(client, channels: list[str]) -> list[str]:
    """Резолвит каналы, которых нет в кэше, по одному с паузой и лимитом. Возвращает список всё ещё нерезолвленных."""
    missing = [ch for ch in channels if not is_cached(client, ch)]
    if not missing:
        return []
    print(f"не в кэше: {len(missing)} каналов, резолвлю до {MAX_RESOLVES} с паузой {RESOLVE_PAUSE}s…")
    done = 0
    for ch in list(missing):
        if done >= MAX_RESOLVES or flood_active():
            break
        try:
            remember_entity(client, ch, await client.get_input_entity(ch))
            missing.remove(ch)
            done += 1
        except FloodWaitError as e:
            note_flood(e.seconds, f"резолв @{ch}")
            break
        except Exception as e:
            print(f"  @{ch}: {type(e).__name__}: {str(e)[:60]}")
            missing.remove(ch)          # нет такого канала / приватный: больше не пробуем в этом запуске
        await asyncio.sleep(RESOLVE_PAUSE)
    if missing:
        print(f"  осталось нерезолвленных: {len(missing)} (дорезолвятся при следующих запусках, пока не опрашиваются)")
    return missing


# ── состояние ─────────────────────────────────────────────────────────────────

def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        return json.load(open(STATE_FILE, encoding="utf-8"))
    base = v.load_state()            # первый запуск: продолжаем с места, где остановился vac_bot.py
    print(f"watch_state: создаю из {os.path.basename(v.STATE_FILE)} ({len(base)} каналов)")
    return {k: {"last_id": s.get("last_id", 0)} for k, s in base.items()}


def save_state(state: dict):
    tmp = STATE_FILE + ".tmp"
    json.dump(state, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, STATE_FILE)


# ── таблица ───────────────────────────────────────────────────────────────────

def _wait_lock(path: str, what: str, max_sec: int = 600):
    t0 = time.time()
    while os.path.exists(path) and time.time() - t0 < max_sec:
        if time.time() - t0 < 1:
            print(f"  жду, пока закончит {what}...")
        time.sleep(2)


def known_links() -> set[str]:
    if not os.path.exists(XLSX_FILE):
        return set()
    try:
        return set(pd.read_excel(XLSX_FILE, usecols=["post_link"], dtype=str)["post_link"].dropna())
    except Exception:
        return set()


def append_rows(rows: list[dict]):
    """Дописывает строки в таблицу профиля (дедуп по post_link и по тексту), не трогая чужие строки."""
    if not rows or DRY:
        return
    _wait_lock(RESP_LOCK, "responder.py")
    open(WATCH_LOCK, "w").close()
    try:
        df = pd.read_excel(XLSX_FILE, dtype=str).fillna("") if os.path.exists(XLSX_FILE) else pd.DataFrame()
        new = pd.DataFrame(rows)
        if len(df):
            new = new[~new["post_link"].isin(set(df["post_link"]))]
            norm = lambda s: s.astype(str).str.lower().str.replace(r"\W+", "", regex=True).str[:300]
            new = new[~norm(new["raw_text"]).isin(set(norm(df["raw_text"])))]
        if not len(new):
            return
        df = pd.concat([df, new], ignore_index=True)
        df = df.sort_values(["posted_at", "run_id"], ascending=False, kind="stable").reset_index(drop=True)
        df.to_excel(XLSX_FILE, index=False)
    finally:
        if os.path.exists(WATCH_LOCK):
            os.remove(WATCH_LOCK)


def mark_applied(post_link: str, contact: str):
    if DRY:
        return
    _wait_lock(RESP_LOCK, "responder.py")
    open(WATCH_LOCK, "w").close()
    try:
        df = pd.read_excel(XLSX_FILE, dtype=str).fillna("")
        m = df["post_link"] == post_link
        df.loc[m, "applied_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        df.loc[m, "contact_used"] = contact
        df.loc[m, "notes"] = "watch.py --approve"
        df.to_excel(XLSX_FILE, index=False)
    finally:
        if os.path.exists(WATCH_LOCK):
            os.remove(WATCH_LOCK)


# ── разбор поста (как process() в vac_bot.py) ─────────────────────────────────

async def message_text(client, msg, channel: str) -> str:
    text = msg.text or ""
    if msg.photo and len(text) < v.OCR_MIN_TEXT and (v.OCR_ALL or channel.lower() in v.OCR_CHANNELS):
        try:
            ocr_text = await ocr.ocr_message(client, msg)
        except Exception:
            ocr_text = ""
        if ocr_text:
            text = (ocr_text + "\n\n— подпись к посту —\n" + text).strip()
    return text


def parse_post(text: str, channel: str, msg) -> dict | None:
    if not text or not v.is_data_related(text):
        return None
    if PROFILE.get("require_remote") and not v.REMOTE_RE.search(text):
        return None
    analysis = v.heuristic_analyze(text)
    title = (analysis.get("title") or "").strip() or v.fallback_title(text)
    is_card = bool(re.search(r"^\s*🏢", text, re.M))
    if v.RELEVANCE_RE and not (v.RELEVANCE_RE.search(title) or (not is_card and v.RELEVANCE_RE.search(text))):
        return None
    if v.SKIP_RE and v.SKIP_RE.search(title):
        return None
    return {
        "posted_at":    msg.date.strftime("%Y-%m-%d %H:%M"),       # UTC, как в vac_bot.py
        "title":        title[:150],
        "company":      (analysis.get("company") or "").strip(),
        "salary":       v.extract_salary(text),
        "stack":        v.extract_stack(text),
        "tg_contact":   analysis.get("tg_contact") or v.extract_tg_contact(text) or "",
        "apply_link":   v.extract_apply_link(text),
        "post_link":    f"https://t.me/{channel}/{msg.id}",
        "channel":      channel,
        "parsed_at":    datetime.now().strftime("%Y-%m-%d %H:%M"),
        "run_id":       datetime.now().strftime("%Y-%m-%d %H:%M"),
        "applied_at":   "",
        "contact_used": "",
        "notes":        "",
        "raw_text":     text[:4000],
    }


def find_contact(row: dict) -> tuple[str, str] | None:
    raw = row["raw_text"]
    own = str(row.get("channel") or "")
    stored = str(row.get("tg_contact") or "").strip().lstrip("@")
    if stored and (stored.lower() in ("", "nan") or stored.lower() in r.EMAIL_DOMAINS or re.search(r"[\w.+-]@" + re.escape(stored) + r"\b", raw)
                   or r.is_channel_handle(stored, own)):
        stored = ""
    if stored:
        return "telegram", stored
    return r.extract_contact(raw + "\n" + str(row.get("apply_link") or ""), own, r.EMAIL_ENABLED)


def is_hot(row: dict) -> tuple[bool, str]:
    if not r.is_target_role(row["title"]):
        return False, "не та роль"
    if hooks.is_resume(row["raw_text"]):
        return False, "резюме соискателя"
    if r.SKIP_COMPANIES and any(sc in (row["company"] + " " + row["raw_text"]).lower() for sc in r.SKIP_COMPANIES):
        return False, "компания в стоп-листе"
    if PROFILE.get("skip_rf_office", True):
        why = hooks.is_rf_or_office(row["raw_text"], PROFILE.get("office_ok_geo", False))
        if why:
            return False, why
    if not find_contact(row):
        return False, "нет контакта"
    return True, ""


# ── уведомления ───────────────────────────────────────────────────────────────

def mac_notify(title: str, body: str):
    try:
        subprocess.run(["osascript", "-e", f'display notification "{body[:120]}" with title "{title[:60]}"'],
                       capture_output=True, timeout=5)
    except Exception:
        pass


async def notify(client, row: dict, test: bool = False):
    kind, contact = find_contact(row)
    shown = f"@{contact}" if kind == "telegram" else contact
    if PROFILE.get("template") and os.path.exists(PROFILE["template"]):      # ai/hr: фиксированный шаблон
        draft = r.render_template(r.load_template_blocks(PROFILE["template"]), row["title"], row["company"], row["raw_text"], kind)
    else:                                                                     # pa: крючки по тексту вакансии
        draft = hooks.build_message(row["raw_text"], row["title"], row["company"], kind, profile=PROFILE.get("hooks") or "pa")
    posted = datetime.strptime(row["posted_at"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    age = int((datetime.now(timezone.utc) - posted).total_seconds() // 60)
    posted = posted.astimezone()                                   # в карточке — местное время
    head = ("🧪 ТЕСТ (ничего не отправится) " if test else "🔥 ") + row['title'] + (f" — {row['company']}" if row["company"] else "")
    office = hooks.office_note(row["raw_text"]) if PROFILE.get("office_ok_geo") else ""
    body = (f"{head}\n📣 @{row['channel']} · пост {posted:%d.%m %H:%M} ({age} мин назад)"
            + (f" · {row['salary']}" if row.get("salary") else "")
            + (f"\n🏢 {office}" if office else "")
            + f"\n👤 {shown}\n🔗 {row['post_link']}\n\n— черновик —\n{draft}")
    how = ("Отправить: ответь «+» на это сообщение." if APPROVE else
           f"Отправить: DRY_RUN=false python responder.py --profile {PROFILE['name_key']} --since-hours 3  (или запусти наблюдатель с --approve)")
    print(f"\n{'=' * 60}\n{body}\n\n{how}\n{'=' * 60}")
    if DRY:
        return
    item = {"row": row, "kind": kind, "contact": contact, "draft": draft, "test": test}
    if BOT_API and BOT_OWNER:                                      # бот: уведомление со звуком + кнопки
        res = await bot("sendMessage", chat_id=BOT_OWNER, text=body, disable_web_page_preview=True,
                        reply_markup=BOT_KEYBOARD if APPROVE else None)
        if res:
            bot_pending[res["message_id"]] = item
            save_pending()
            mac_notify(row["title"][:60], f"@{row['channel']} · {shown}")
            return
        print("  бот не ответил, карточка уйдёт в Избранное")
    sent = await client.send_message("me", f"{body}\n\n{how}", link_preview=False)
    pending[sent.id] = item
    mac_notify(row["title"][:60], f"@{row['channel']} · {shown}")


async def notify_link(client, row: dict):
    """Подходящий пост без контакта: карточка со ссылкой на отклик, кнопка «Откликнулся» ставит applied в таблице."""
    posted = datetime.strptime(row["posted_at"], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
    age = int((datetime.now(timezone.utc) - posted).total_seconds() // 60)
    posted = posted.astimezone()
    office = hooks.office_note(row["raw_text"]) if PROFILE.get("office_ok_geo") else ""
    apply_link = str(row.get("apply_link") or "").strip()
    if apply_link.startswith("https://t.me/") and apply_link.rstrip("/") == f"https://t.me/{row['channel']}":
        apply_link = ""                                              # ссылка на сам канал — не отклик
    body = (f"📎 {row['title']}" + (f" — {row['company']}" if row["company"] else "")
            + f"\n📣 @{row['channel']} · пост {posted:%d.%m %H:%M} ({age} мин назад)"
            + (f" · {row['salary']}" if row.get("salary") else "")
            + (f"\n🏢 {office}" if office else "")
            + f"\n🔗 {row['post_link']}"
            + (f"\n🌐 {apply_link}" if apply_link else "\n🌐 контакта и ссылки нет: смотри пост")
            + "\n\nКонтакта нет, отклик руками по ссылке. «Откликнулся» отметит в таблице.")
    print(f"\n{'─' * 60}\n{body}\n{'─' * 60}")
    if DRY:
        return
    item = {"row": row, "kind": "link", "contact": apply_link or "форма", "draft": ""}
    if BOT_API and BOT_OWNER:
        res = await bot("sendMessage", chat_id=BOT_OWNER, text=body, disable_web_page_preview=True,
                        reply_markup=FILL_KEYBOARD if FILLABLE_RE.match(apply_link) else LINK_KEYBOARD)
        if res:
            bot_pending[res["message_id"]] = item
            save_pending()
            return
    await client.send_message("me", body, link_preview=False)


async def handle_new(client, channel: str, msg, state: dict, links: set[str]):
    text = await message_text(client, msg, channel)
    row = parse_post(text, channel, msg)
    state[channel] = {"last_id": max(msg.id, state.get(channel, {}).get("last_id", 0))}
    if not row or row["post_link"] in links:
        return
    links.add(row["post_link"])
    append_rows([row])
    hot, why = is_hot(row)
    print(f"  {'🔥' if hot else '📎' if why == 'нет контакта' else '·'} [{channel}] {row['title'][:60]}" + ("" if hot else f"  ({why})"))
    if hot:
        await notify(client, row)
    elif why == "нет контакта" and LINK_CARDS:
        await notify_link(client, row)


# ── опрос неподписанных каналов ───────────────────────────────────────────────

async def poll_channel(client, channel: str, state: dict, links: set[str], sem: asyncio.Semaphore):
    last_id = state.get(channel, {}).get("last_id", 0)
    async with sem:
        if flood_active():
            return
        try:
            kwargs = dict(limit=50)
            if last_id:
                kwargs["min_id"] = last_id
            msgs = []
            async for msg in client.iter_messages(ENTITY.get(channel, channel), **kwargs):
                if not last_id and msg.date < datetime.now(timezone.utc) - timedelta(hours=6):
                    break                       # канал без истории в state: берём только последние 6 часов
                msgs.append(msg)
            for msg in reversed(msgs):          # от старых к новым
                await handle_new(client, channel, msg, state, links)
        except FloodWaitError as e:
            note_flood(e.seconds, f"@{channel}")
        except Exception as e:
            print(f"  @{channel}: {type(e).__name__}: {str(e)[:80]}")


async def poll_all(client, channels: list[str], state: dict, links: set[str]):
    if flood_active():
        wait = FLOOD_UNTIL - time.time() + 5
        print(f"[{datetime.now():%H:%M}] FloodWait: жду {wait / 60:.0f} мин до {datetime.fromtimestamp(FLOOD_UNTIL):%H:%M}")
        await asyncio.sleep(wait)
    ready = [ch for ch in channels if is_cached(client, ch)]      # без резолва: только каналы из кэша сессии
    t0 = time.time()
    sem = asyncio.Semaphore(8)
    await asyncio.gather(*[poll_channel(client, ch, state, links, sem) for ch in ready])
    save_state(state)
    skipped = len(channels) - len(ready)
    print(f"[{datetime.now():%H:%M}] опрос {len(ready)} каналов за {time.time() - t0:.0f} с"
          + (f" (пропущено {skipped} без кэша)" if skipped else ""))
    if not flood_active():
        await warm_resolve(client, channels)                       # дорезолвить остаток между опросами


# ── подтверждение «+» в Избранном ─────────────────────────────────────────────

async def send_item(client, item: dict) -> str:
    """Отправка черновика контакту из карточки от аккаунта наблюдателя. Возвращает строку-статус для ответа."""
    row, kind, contact, draft = item["row"], item["kind"], item["contact"], item["draft"]
    if kind == "link":
        return "✗ у этой вакансии нет контакта, отклик только по ссылке"
    if item.get("test"):
        return f"✅ тест: кнопка сработала, здесь ушёл бы черновик → {'@' + contact if kind == 'telegram' else contact} (ничего не отправлено)"
    t0 = time.time()
    if kind == "telegram":
        shown = f"@{contact}"
        print(f"[{datetime.now():%H:%M:%S}] → {shown}: отправка… ({row['title'][:50]})")
        st = await r.chat_status(contact, client, PROFILE.get("resend_after_days", 30))
        if st["recent_application"]:
            return f"@{contact}: уже писали за последние {PROFILE.get('resend_after_days', 30)} дн., не отправляю"
        ok = await r.send_telegram_message(contact, draft, client)
    else:
        shown = contact
        if not r.EMAIL_ENABLED:
            return f"✗ email выключен (нет EMAIL_FROM/EMAIL_PASSWORD в .env) → {shown}"
        print(f"[{datetime.now():%H:%M:%S}] ✉ → {shown}: отправка… ({row['title'][:50]})")
        # SMTP синхронный: в отдельном потоке, чтобы не стопорить опрос каналов и кнопки бота
        ok = await asyncio.to_thread(r.send_email_message, contact, f"Отклик на вакансию {hooks.clean_title(row['title'])}", draft)
    if ok:
        # запись в таблицу тоже в потоке: может ждать, пока responder.py отпустит файл (до 10 мин)
        await asyncio.to_thread(mark_applied, row["post_link"], shown)
        print(f"[{datetime.now():%H:%M:%S}] ✓ отправлено → {shown} за {time.time() - t0:.0f} с: {row['title'][:50]}")
        return f"✅ отправлено → {shown}"
    print(f"[{datetime.now():%H:%M:%S}] ✗ не удалось → {shown}: {row['title'][:50]}")
    return f"✗ не удалось отправить → {shown} (см. watch_ai.log)"


async def approve_handler(client, event):
    if not event.message.reply_to or not APPROVE_RE.match(event.raw_text or ""):
        return
    item = pending.pop(event.message.reply_to.reply_to_msg_id, None)
    if not item:
        return
    await event.reply(await send_item(client, item))


async def bot_resolve(client, msg_id: int, action: str, text: str):
    """Кнопка или «+» на карточке бота: отправить / пропустить, убрать кнопки, дописать статус в карточку."""
    item = bot_pending.get(msg_id)
    if not item:
        return "карточка устарела: уже обработана"
    if item.get("busy"):
        return "уже отправляю, подожди"
    if action == "fill":                                 # карточка-ссылка: открыть браузер с заполненной формой
        status = fill_form_in_browser(item)
        print(f"[{datetime.now():%H:%M:%S}] {status[:40]}: {item['row']['title'][:50]}")
        return status                                    # карточка остаётся в ожидании с кнопками
    if action == "done":                                 # карточка-ссылка: отклик сделан руками
        row = item["row"]
        await asyncio.to_thread(mark_applied, row["post_link"], item["contact"])
        print(f"[{datetime.now():%H:%M:%S}] ✅ отмечено вручную → {item['contact'][:60]}: {row['title'][:50]}")
        status = "✅ отмечено: откликнулся по ссылке"
    elif action == "send":
        if not APPROVE:
            status = "наблюдатель запущен без --approve, отправка выключена"
        else:
            item["busy"] = True                         # карточка остаётся в pending до результата: падение процесса её не теряет
            await bot("editMessageText", chat_id=BOT_OWNER, message_id=msg_id,
                      text=f"{text}\n\n⏳ отправляю…", disable_web_page_preview=True)
            try:
                status = await asyncio.wait_for(send_item(client, item), timeout=900)
            except Exception as e:
                status = f"✗ ошибка отправки: {type(e).__name__}: {str(e)[:80]}"
                print(f"[{datetime.now():%H:%M:%S}] {status}")
            item.pop("busy", None)
            if status.startswith("✗"):                  # не ушло: кнопки остаются, можно нажать ещё раз
                await bot("editMessageText", chat_id=BOT_OWNER, message_id=msg_id,
                          text=f"{text}\n\n{status}", disable_web_page_preview=True, reply_markup=BOT_KEYBOARD)
                return status
    else:
        status = "⏭ пропущено"
    bot_pending.pop(msg_id, None)
    save_pending()
    await bot("editMessageText", chat_id=BOT_OWNER, message_id=msg_id,
              text=f"{text}\n\n{status}", disable_web_page_preview=True)
    return status


async def purge_resume_cards():
    """Снять с ожидания карточки, которые по текущим правилам оказались резюме соискателей (после обновления фильтра)."""
    stale = [mid for mid, it in bot_pending.items() if not it.get("test") and hooks.is_resume(it["row"].get("raw_text", ""))]
    for mid in stale:
        it = bot_pending.pop(mid)
        await bot("editMessageText", chat_id=BOT_OWNER, message_id=mid, disable_web_page_preview=True,
                  text=f"⏭ снято: это резюме соискателя, не вакансия\n{it['row']['title'][:80]}\n{it['row']['post_link']}")
        print(f"  снял карточку-резюме: {it['row']['title'][:50]}")
    if stale:
        save_pending()


async def send_digest(client, hours: int = 24, limit: int = 30, hot_only: bool = False) -> int:
    """Карточки по всем подходящим постам из таблицы за N часов без отклика (горячие и со ссылкой), новые → старые."""
    if not os.path.exists(XLSX_FILE):
        return 0
    df = pd.read_excel(XLSX_FILE, dtype=str).fillna("")
    df["_dt"] = pd.to_datetime(df["posted_at"], errors="coerce")
    df = df[(df["_dt"] >= pd.Timestamp.now() - pd.Timedelta(hours=hours)) & (df["applied_at"] == "")].sort_values("_dt", ascending=False)
    carded = {v["row"]["post_link"] for v in bot_pending.values()}
    seen, n = set(), 0
    for _, rw in df.iterrows():
        d = rw.to_dict(); d.pop("_dt", None)
        if d["post_link"] in carded or d["title"] in seen:
            continue
        hot, why = is_hot(d)
        if not hot and (hot_only or why != "нет контакта"):
            continue
        seen.add(d["title"])
        await (notify(client, d) if hot else notify_link(client, d))
        n += 1
        if n >= limit:
            break
        await asyncio.sleep(0.4)
    return n


async def send_test_card(client):
    """Тестовая карточка по последней вакансии с TG-контактом из таблицы: кнопки работают, отправки нет."""
    row = None
    if os.path.exists(XLSX_FILE):
        df = pd.read_excel(XLSX_FILE, dtype=str).fillna("")
        for _, rw in df.iloc[::-1].iterrows():
            d = rw.to_dict()
            fc = find_contact(d)
            if fc and fc[0] == "telegram" and is_hot(d)[0]:
                row = d
                break
    if row is None:
        row = {"title": "AI Engineer (тест)", "company": "Test Co", "channel": "test_channel", "salary": "",
               "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
               "post_link": "https://t.me/test_channel/1", "raw_text": "AI Engineer, remote. Контакт: @dazunduev"}
    await notify(client, row, test=True)


async def bot_hello() -> bool:
    """Приветствие владельцу; успех = бот может писать (Start нажат) → карточки идут через бота."""
    global BOT_OWNER
    res = await bot("sendMessage", chat_id=BOT_ME, disable_web_page_preview=True,
                    text=f"🟢 Наблюдатель запущен: {PROFILE['label']}, каналов {len(v.CHANNELS)}, "
                         f"approve {'да' if APPROVE else 'нет'}" + (f", ожидают решения: {len(bot_pending)}" if bot_pending else ""))
    BOT_OWNER = BOT_ME if res else 0
    return bool(res)


async def bot_loop(client):
    """Long-polling Bot API: кнопки под карточками, ответы «+» на них, /start и /status."""
    offset = 0
    while True:
        updates = await bot("getUpdates", offset=offset, timeout=25, allowed_updates=["callback_query", "message"])
        if updates is None:
            await asyncio.sleep(5)
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                cq = u.get("callback_query")
                if cq:
                    if cq["from"]["id"] != BOT_ME:
                        await bot("answerCallbackQuery", callback_query_id=cq["id"], text="Это не ваш бот")
                        continue
                    m = cq.get("message") or {}
                    status = await bot_resolve(client, m.get("message_id", 0), cq.get("data", "skip"), m.get("text", ""))
                    await bot("answerCallbackQuery", callback_query_id=cq["id"], text=status[:180])
                    continue
                msg = u.get("message") or {}
                if msg.get("from", {}).get("id") != BOT_ME:
                    continue
                text = msg.get("text", "")
                reply = msg.get("reply_to_message")
                if reply and APPROVE_RE.match(text):
                    await bot_resolve(client, reply["message_id"], "send", reply.get("text", ""))
                elif text.startswith("/start"):
                    if await bot_hello():
                        print("бот: владелец нажал Start, карточки теперь идут в личку")
                elif text.startswith("/test"):
                    await send_test_card(client)
                elif text.startswith("/digest"):
                    parts = text.split()
                    hours = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 24
                    hot_only = "hot" in parts                      # /digest 240 hot → только посты с контактом
                    n = await send_digest(client, hours, hot_only=hot_only)
                    await bot("sendMessage", chat_id=BOT_OWNER, text=f"/digest {hours}ч{' hot' if hot_only else ''}: отправил {n} карточек")
                elif text.startswith("/status"):
                    await bot("sendMessage", chat_id=BOT_OWNER,
                              text=f"Профиль {PROFILE['name_key']} · ожидают решения: {len(bot_pending)}"
                                   + (f" · FloodWait до {datetime.fromtimestamp(FLOOD_UNTIL):%H:%M}" if flood_active() else ""))
            except Exception as e:
                print(f"  bot_loop: {type(e).__name__}: {str(e)[:100]}")


# ── main ──────────────────────────────────────────────────────────────────────

async def main():
    print(f"Профиль: {PROFILE['label']} | каналов: {len(v.CHANNELS)} | опрос каждые {POLL_MIN} мин | "
          f"approve: {'да' if APPROVE else 'нет'}{' | DRY' if DRY else ''}")
    if PROFILE.get("require_cv", True) and not os.path.exists(r.CV_FILE) and APPROVE:
        print(f"СТОП: нет PDF {r.CV_FILE}, а профиль требует вложение"); return
    if WARM_FROM and os.path.exists(SESSION + ".session"):
        added = import_entity_cache(WARM_FROM, SESSION)
        if added:
            print(f"кэш каналов: +{added} из {os.path.basename(WARM_FROM)} (тот же аккаунт)")
    load_entities()
    client = TelegramClient(SESSION, v.API_ID, v.API_HASH)
    await client.start()
    me = await client.get_me()
    print(f"Аккаунт: {me.first_name} @{me.username or ''}")
    global BOT_ME, BOT_OWNER
    if BOT_API and not ONCE:
        BOT_ME = me.id
        load_pending()
        if await bot_hello():
            print(f"бот: карточки идут в личку (ожидают решения: {len(bot_pending)})")
            await purge_resume_cards()
        else:
            print("бот: не смог написать владельцу — открой бота в Telegram и нажми Start, подхвачу сам; пока карточки идут в Избранное")

    if JOIN_CORE and os.path.exists(CORE_FILE):
        core = [l.partition("#")[0].strip().lstrip("@") for l in open(CORE_FILE, encoding="utf-8") if l.partition("#")[0].strip()]
        for ch in core:
            try:
                await client(JoinChannelRequest(ch)); print(f"  подписался: @{ch}")
            except FloodWaitError as e:
                note_flood(e.seconds, f"подписка @{ch}"); break
            except Exception as e:
                print(f"  @{ch}: {type(e).__name__}: {str(e)[:60]}")
            await asyncio.sleep(3)

    joined = set()
    async for d in client.iter_dialogs():
        u = getattr(d.entity, "username", None)
        if u:
            joined.add(u.lower())
    live = [ch for ch in v.CHANNELS if ch.lower() in joined]
    polled = [ch for ch in v.CHANNELS if ch.lower() not in joined]
    cached = sum(1 for ch in polled if is_cached(client, ch))
    print(f"мгновенно (подписан): {len(live)} | опросом: {len(polled)} (в кэше {cached})")
    await warm_resolve(client, polled)

    state = load_state()
    links = known_links()

    if not ONCE:
        @client.on(events.NewMessage(chats=live or None, incoming=True))
        async def on_post(event):
            ch = getattr(event.chat, "username", None)
            if not ch or ch.lower() not in {c.lower() for c in live}:
                return
            await handle_new(client, ch, event.message, state, links)
            save_state(state)

        if APPROVE:
            @client.on(events.NewMessage(chats="me", outgoing=True))
            async def on_me(event):
                await approve_handler(client, event)

    bot_task = asyncio.create_task(bot_loop(client)) if BOT_ME else None
    if not ONCE:   # kill -USR1 <pid> → тестовая карточка (проверка бота/Избранного без ожидания вакансии)
        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, lambda: asyncio.ensure_future(send_test_card(client)))
    try:
        while True:
            await poll_all(client, polled if not ONCE else v.CHANNELS, state, links)
            if ONCE:
                break
            await asyncio.sleep(POLL_MIN * 60)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        if bot_task:
            bot_task.cancel()
        save_state(state)
        await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
