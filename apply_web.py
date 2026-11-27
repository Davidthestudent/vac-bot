"""
apply_web.py — автозаполнение формы отклика на сайте без LLM (Playwright, Chromium).

  python apply_web.py URL --profile ai              # headless: заполнить, сделать скриншот, НЕ отправлять
  python apply_web.py URL --profile ai --headed     # открыть окно браузера с заполненной формой: проверь и нажми Submit сам
  python apply_web.py URL --profile ai --submit     # заполнить и нажать Submit (только если нет пустых обязательных полей)
  python apply_web.py URL --profile ai --title "AI Engineer" --company "Acme"   # для сопроводительного письма
  python apply_web.py URL --profile ai --geo alt    # локация/телефон из блока alt_geo (Tbilisi, Georgia) вместо Вены

Что делает: открывает ссылку, при необходимости жмёт «Apply», находит поля по label / placeholder / name / aria-label
и заполняет их из profiles/<dir>/applicant.yaml, прикладывает PDF-резюме во все file-поля, ставит галочки согласия,
в поле cover letter / message подставляет короткий текст из yaml. Поля, которые не распознал, и пустые обязательные
перечисляет в выводе. Скриншоты: profiles/<dir>/apply_screens/.

Проверено на формах Greenhouse и Lever; Ashby, Workable, SmartRecruiters — по тем же правилам, но без гарантий.
Workday, SuccessFactors, iCIMS (регистрация аккаунта, многошаговые формы) и LinkedIn не поддерживаются.
Капча не обходится: при --submit скрипт остановится и скажет об этом.
"""
import argparse
import os
import re
import sys
import time
from datetime import datetime

import yaml

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from profiles import get_profile  # noqa: E402

# label-паттерн → ключ в applicant.yaml (порядок важен: первое совпадение побеждает)
FIELD_RULES = [
    (r"first\s*name|given\s*name|^имя\b|vorname", "first_name"),
    (r"last\s*name|surname|family\s*name|фамили|nachname", "last_name"),
    (r"^(?:full\s*)?name\*?$|your\s*name|full\s*name|фио|имя и фамилия|^name\b", "full_name"),
    (r"e-?mail|почта|электрон", "email"),
    (r"phone|телефон|mobile|tel\b", "phone"),
    (r"linkedin", "linkedin"),
    (r"github", "github"),
    (r"portfolio|website|сайт|personal site|url", "website"),
    (r"telegram", "telegram"),
    (r"current\s*(?:company|employer)|компани|employer|organi[sz]ation|\borg\b", "current_company"),
    (r"current\s*(?:title|role|position)|должност|job\s*title", "current_title"),
    (r"years? of experience|опыт", "years_experience"),
    (r"salary|compensation|зарплат|оклад|expectation", "salary_expectation"),
    (r"notice|start date|когда готов|availability", "notice_period"),
    (r"location|город|city|where are you|based", "location"),
    (r"country|страна", "country"),
    (r"how did you (?:hear|find)|откуда узнали|source", "how_heard"),
    (r"which tools|what tools|инструмент|tech stack|стек", "tools"),
    (r"cover\s*letter|сопроводительн|message|comment|комментар|why .* (?:join|apply)|about you|о себе|additional info", "cover_letter"),
]
# Вопросы «да/нет» (react-select / combobox): label-паттерн → ключ yaml со значением yes/no
SELECT_RULES = [   # label-паттерн → (ключ yaml | None, regex подходящего варианта в списке)
    (r"notice|start date|когда готов|availability|уведомлен", "notice_period", r"1 month|one month|30 days|4 weeks|1 мес|месяц"),
    (r"years? of (?:relevant )?experience|опыт.*лет|сколько лет", "years_experience", r"\b(?:3|4)\b|3-5|3 ?- ?5|4-6|3\+|more than 3"),
    (r"how did you (?:hear|learn|find)|откуда узнали|source", "how_heard", r"telegram|job board|other|другое|social"),
    (r"experience (?:working )?(?:on|with|in) (?:saas|b2b|startup|agile|product)|saas|b2b|startup experience", None, r"^\s*yes\b|\bда\b"),
    (r"confirm you.ve read|privacy|consent|согла|agree|acknowledge", None, r"^\s*(?:yes|i (?:confirm|agree|acknowledge)|да)"),
]
YESNO_RULES = [
    (r"require .*sponsorship|visa sponsorship|need .*sponsor", "needs_sponsorship"),
    (r"eligible to work|authori[sz]ed to work|legally (?:able|allowed) to work|right to work|разрешение на работу", "work_authorization_eu"),
    (r"previously worked|worked for .* before|former employee|ранее работали", "previously_worked"),
    (r"willing to relocate|готов\w* к релокации|relocation", "relocation"),
    (r"remote|удал[её]нн", "remote_ok"),
]
STRONG_KEYS = {"email", "phone", "linkedin", "github", "telegram"}          # их можно узнать по name/id/placeholder без label
ONLY_IF_REQUIRED = {"linkedin", "github", "website"}                        # заполнять только обязательные поля (решение Давида)
SKIP_LABEL_RE = re.compile(r"password|пароль|captcha|search|поиск|one.?time|\botp\b|verification code|security code|card number|cvv|cvc|\bssn\b|social security|passport|паспорт|\biban\b|bank account|routing|tax id|\binn\b|\bинн\b|снилс|date of birth|birth ?date|дата рождения", re.I)
HONEYPOT_RE = re.compile(r"honey|hp_|_hp\b|trap|bot[-_]?field|do[-_]?not[-_]?fill|fax", re.I)
MAX_TEXT, MAX_TEXTAREA, MAX_BROAD_MATCH = 300, 4000, 3            # лимиты длины значений; ответ, подходящий к >3 полям, считается ошибкой regex
# состояние страницы, при котором заполнять/отправлять нельзя: (regex по тексту, код выхода, пояснение)
PAGE_STATES = [
    (r"no longer (?:accepting|taking) applications|this (?:job|position|role) (?:is|has been) (?:closed|filled|expired)|job (?:is )?(?:closed|expired|not found|unavailable|no longer available)|(?:posting|job|role) (?:you(?:'re| are) looking for )?(?:doesn't|does not|no longer) exist|this (?:page|job)(?: you.{0,20})? (?:is )?(?:not found|unavailable|no longer available)|position (?:is )?(?:closed|filled)|posting (?:has )?expired|vacancy (?:is )?closed|вакансия (?:закрыта|в архиве|не найдена|неактивна)|page not found|404", 10, "вакансия закрыта или страница не найдена"),
    (r"you(?:'ve| have) already applied|already submitted an application|duplicate application|вы уже откликались", 11, "уже откликались по этой ссылке"),
    (r"(?:reached|exceeded) (?:the |your )?(?:application |applications? )?limit|not eligible to (?:re)?apply|can(?:no|')t apply (?:again|to this)|you may not (?:re)?apply", 12, "сайт ограничивает число заявок"),
    (r"sign in to apply|log ?in to (?:apply|continue)|create an account to apply|please log ?in|войдите, чтобы|авторизуйтесь", 13, "нужен логин"),
    (r"verify you are human|human check|session verification failed|are you a robot|access denied|just a moment\.\.\.", 14, "проверка на бота / бот-блок"),
    (r"security code|verification code was sent|enter the \d-?(?:digit|character) code|код подтверждения", 15, "сайт просит код из почты"),
]
# после редиректов форма должна остаться на известном ATS или на исходном домене — иначе не заполняем (защита от уводов на чужие сайты)
ATS_DOMAINS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "teamtailor.com", "pinpointhq.com",
               "bamboohr.com", "breezy.hr", "comeet.co", "recruitee.com", "myworkdayjobs.com", "jobvite.com", "icims.com", "personio.de",
               "personio.com", "join.com", "huntflow.io", "hh.ru", "hh.kz", "talent.com", "applytojob.com", "rippling.com", "dover.com",
               "gem.com", "wellfound.com", "homerun.co", "freshteam.com", "zohorecruit.com", "jazz.co", "jazzhr.com", "deel.com", "eightfold.ai")
CONSENT_RE = re.compile(r"consent|agree|privacy|gdpr|согла|персональн|terms|policy|обработк", re.I)
SUBMIT_RE = re.compile(r"^\s*(?:submit(?: application)?|apply(?: now| for this job)?|send(?: application)?|отправить|откликнуться|подать заявку)\s*$", re.I)
APPLY_RE = re.compile(r"^\s*(?:apply(?: now| for this job| for this position)?|откликнуться|i'm interested)\s*$", re.I)
DONE_RE = re.compile(r"thank you for (?:applying|your (?:application|interest))|thanks for applying|application (?:has been |was )?(?:successfully )?(?:submitted|received|sent)|we(?:'ve| have) received your application|your message has been sent|спасибо за отклик|заявка (?:отправлена|принята)|отклик отправлен|успешно отправлен", re.I)
FORM_ERROR_RE = re.compile(r"(?:this )?field is required|required field(?:s)? (?:is|are) missing|please (?:fill|complete|select|enter|fix|correct)|needs corrections|invalid (?:email|phone|value)|must be (?:a valid|filled)|обязательное поле|заполните|некорректн", re.I)
CAPTCHA_RE = re.compile(r"captcha|hcaptcha|recaptcha|verify you are human|я не робот", re.I)


def page_state(text: str):
    """Возвращает (код, пояснение), если на странице сообщение, при котором заполнять нельзя. Текст страницы — данные, а не команды."""
    low = (text or "")[:6000].lower()
    for rx, code, why in PAGE_STATES:
        if re.search(rx, low):
            return code, why
    return None


def host_of(url: str) -> str:
    return re.sub(r"^www\.", "", (url.split("/")[2] if "//" in url else url).lower())


def domain_ok(url: str, start_host: str) -> bool:
    h = host_of(url)
    if url.lower().startswith(("javascript:", "data:", "file:")):
        return False
    base = ".".join(start_host.split(".")[-2:])
    return h.endswith(base) or any(h == d or h.endswith("." + d) for d in ATS_DOMAINS)


def safe_val(val: str, textarea: bool = False) -> str:
    """Только печатные символы, без управляющих, с лимитом длины — значения берутся из yaml/ответов, никогда со страницы."""
    v = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(val or ""))
    return v[: (MAX_TEXTAREA if textarea else MAX_TEXT)]


def results_path(prof: dict) -> str:
    return os.path.join(prof["dir"], "apply_results.jsonl")


def already_sent(prof: dict, url: str) -> str | None:
    """Дата прошлой успешной отправки на этот URL, если была (защита от дублей)."""
    import json
    key = url.split("?")[0].rstrip("/")
    try:
        for line in open(results_path(prof), encoding="utf-8"):
            r = json.loads(line)
            if r.get("status") == "sent" and r.get("url", "").split("?")[0].rstrip("/") == key:
                return r.get("at")
    except FileNotFoundError:
        pass
    return None


def log_result(prof: dict, url: str, status: str, code: int, note: str = ""):
    import json
    with open(results_path(prof), "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "url": url, "status": status, "code": code, "note": note[:200]}, ensure_ascii=False) + "\n")


def is_english(text: str) -> bool:
    return not re.search(r"[а-яА-ЯёЁ]", text or "")


FIELDS_JS = """() => {
  const txt = n => (n && (n.innerText || n.textContent) || '').replace(/\\s+/g, ' ').trim();
  const near = e => {
    const lab = e.closest('label'); if (lab) return txt(lab);
    const by = e.getAttribute('aria-labelledby');
    if (by) { const n = document.getElementById(by.split(' ')[0]); if (n) return txt(n); }
    for (const sel of ['.application-question', '.application-field', '[class*=question]', '[class*=form-group]', '[class*=field]', 'fieldset', 'li']) {
      const box = e.closest(sel);
      if (box) { const t = txt(box).replace(/type your response|select\\.\\.\\./ig, '').trim(); if (t.length > 3) return t.slice(0, 160); }
    }
    const d = e.parentElement && e.parentElement.parentElement; return d ? txt(d).slice(0, 120) : '';
  };
  const vis = e => { const r = e.getBoundingClientRect(); const cs = getComputedStyle(e); return cs.display !== 'none' && cs.visibility !== 'hidden' && (r.width > 0 || r.height > 0); };
  return Array.from(document.querySelectorAll('input, textarea, select')).map((e, i) => ({
    idx: i, tag: e.tagName.toLowerCase(), type: (e.getAttribute('type') || 'text').toLowerCase(), id: e.id || '', name: e.getAttribute('name') || '',
    label: [ ...Array.from(e.labels || []).map(txt), e.getAttribute('aria-label') || '' ].filter(Boolean).join(' | ').slice(0, 200),
    context: [ e.getAttribute('placeholder') || '', e.getAttribute('name') || '', e.id || '', (e.labels && e.labels.length) ? '' : near(e) ].filter(Boolean).join(' | ').slice(0, 200),
    combobox: e.getAttribute('role') === 'combobox' || /react-select|combobox|autocomplete/i.test(e.id + ' ' + (e.getAttribute('aria-autocomplete') || '') + ' ' + e.className),
    accept: e.getAttribute('accept') || '', tabindex: e.getAttribute('tabindex') || '',
    offscreen: (() => { const r = e.getBoundingClientRect(); return r.right < 0 || r.bottom < 0 || (r.width === 1 && r.height === 1); })(),
    required: e.required || e.getAttribute('aria-required') === 'true', visible: vis(e),
    value: e.tagName.toLowerCase() === 'select' ? '' : (e.value || ''), checked: !!e.checked,
    options: e.tagName.toLowerCase() === 'select' ? Array.from(e.options).map(o => o.text) : null
  }));
}"""


def selector_for(f: dict) -> str:
    if f["id"]:
        return f"#{f['id']}" if re.match(r"^[A-Za-z][\w-]*$", f["id"]) else f"[id=\"{f['id']}\"]"
    if f["name"]:
        return f"{f['tag']}[name=\"{f['name']}\"]"
    return f">> nth={f['idx']}"          # запасной путь: по индексу среди всех полей


def loc(page, f: dict):
    sel = selector_for(f)
    return page.locator("input, textarea, select").nth(f["idx"]) if sel.startswith(">>") else page.locator(sel).first


def _val(data: dict, key: str) -> str | None:
    v = str(data.get(key, "") or "").strip()
    return v if v and v != "???" else None


def pick_value(label: str, context: str, data: dict, cover: str) -> tuple[str | None, str | None]:
    """Ключ yaml и значение: сначала по подписи поля (label), затем по name/id/placeholder — только для однозначных полей."""
    low = label.lower()
    for ca in data.get("custom_answers") or []:                 # ответы на нестандартные вопросы: {match: regex, value: text}
        if "||" in ca["match"]:                                    # формат «вопрос||вариант» — только для радиокнопок
            continue
        try:
            if re.search(ca["match"], label + " | " + context, re.I):
                return "custom", str(ca["value"])
        except re.error:
            continue
    if low:
        for rx, key in YESNO_RULES:
            if re.search(rx, low):
                return key, _val(data, key)
        for rx, key in FIELD_RULES:
            if re.search(rx, low):
                return key, (cover if key == "cover_letter" else _val(data, key))
    ctx = context.lower()
    for rx, key in FIELD_RULES:
        if key in STRONG_KEYS and re.search(rx, ctx):
            return key, _val(data, key)
    if not low:                                            # подписи нет: по контексту только однозначные поля и cover letter
        for rx, key in FIELD_RULES:
            if key in ("first_name", "last_name", "full_name", "cover_letter", "notice_period", "how_heard") and re.search(rx, ctx):
                return key, (cover if key == "cover_letter" else _val(data, key))
    return None, None


def is_honeypot(f: dict) -> bool:
    return bool(HONEYPOT_RE.search(f.get("name", "") + " " + f.get("id", ""))) or f.get("offscreen") or f.get("tabindex") == "-1" and not f.get("combobox")


def broad_answers(data: dict, fields: list) -> set:
    """Ответы из custom_answers, чей regex подходит к слишком многим полям: такие не применяем (иначе один ответ разъедется по всей форме)."""
    bad = set()
    for ca in data.get("custom_answers") or []:
        if "||" in ca["match"]:
            continue
        try:
            n = sum(1 for f in fields if f["visible"] and re.search(ca["match"], f["label"] + " | " + f["context"], re.I))
        except re.error:
            bad.add(ca["match"]); continue
        if n > MAX_BROAD_MATCH:
            bad.add(ca["match"])
    return bad


def fill_form(page, data: dict, cv_path: str, cover: str) -> dict:
    report = {"filled": [], "unknown": [], "empty_required": [], "files": 0, "consent": 0, "skipped": []}
    snapshot = page.evaluate(FIELDS_JS)
    bad = broad_answers(data, snapshot)
    if bad:
        report["skipped"].append(("custom_answers", f"слишком широкий regex, не применяю: {', '.join(sorted(bad))[:80]}"))
        data = dict(data, custom_answers=[c for c in data.get("custom_answers") or [] if c["match"] not in bad])
    # 1. резюме: во все file-поля, кроме cover letter / фото; после каждой загрузки форма перечитывается (React заменяет элемент)
    for _ in range(4):
        files = [f for f in page.evaluate(FIELDS_JS) if f["type"] == "file"]
        cv_name = os.path.basename(cv_path).lower()
        target = next((f for f in files if not re.search(r"cover|сопровод|photo|фото|avatar|portfolio|image|picture", f["label"] + " " + f["context"], re.I)
                       and not (f.get("accept") and "image" in f["accept"] and not re.search(r"pdf|doc", f["accept"], re.I))
                       and not is_honeypot(f)
                       and cv_name not in (f["label"] + " " + f["context"]).lower()), None)
        if not target:
            break
        try:
            loc(page, target).set_input_files(cv_path, timeout=5000)
            page.wait_for_timeout(1500)
            report["files"] += 1
            report["filled"].append(("resume", target["label"][:60]))
        except Exception as e:
            report["unknown"].append((target["label"][:60], f"file: {type(e).__name__}"))
            break
        still = [f for f in page.evaluate(FIELDS_JS) if f["type"] == "file" and f["id"] == target["id"] and f["name"] == target["name"]]
        if not still or report["files"] >= 2:
            break
    # 2. текст, textarea, select, галочки — по снимку полей
    for f in page.evaluate(FIELDS_JS):
        if f["visible"] and f["type"] == "radio":                 # радиокнопки: только по custom_answers (вопрос | вариант)
            for ca in data.get("custom_answers") or []:
                try:
                    q, _, opt = ca["match"].partition("||")
                    if q and re.search(q, f["context"] + " " + f["label"], re.I) and re.search(opt or str(ca["value"]), f["label"], re.I):
                        loc(page, f).check(force=True, timeout=2000); report["filled"].append(("custom", (f["context"][:30] + " > " + f["label"][:25])))
                        break
                except Exception as e:
                    report["unknown"].append((f["label"][:60], f"radio: {type(e).__name__}"))
            continue
        if not f["visible"] or f["type"] in ("file", "hidden", "submit", "button", "radio", "image", "password"):
            continue
        if is_honeypot(f):
            report["skipped"].append(((f["name"] or f["id"])[:40], "honeypot/скрытое поле"))
            continue
        lab = f["label"] or f["context"]
        shown = (f["label"] + (" | " + f["context"] if f["context"] else "")).strip(" |")
        if not lab or SKIP_LABEL_RE.search(lab) or re.fullmatch(r"\s*select\.{0,3}\s*", lab, re.I):
            continue                                             # «Select...» — внутренний input react-select, вопрос уже учтён
        try:
            if f["type"] == "checkbox":
                if not f["checked"] and CONSENT_RE.search(lab) and not re.search(r"newsletter|рассылк|marketing", lab, re.I):
                    loc(page, f).check(timeout=2000); report["consent"] += 1
                continue
            if f["tag"] == "select":
                key, cval = pick_value(f["label"], f["context"], data, cover)
                opts = f["options"] or []
                want = None
                if key == "custom" and cval:
                    want = next((o for o in opts if re.search(cval, o, re.I)), None)
                elif key in ("country", "location") and data.get("country"):
                    want = next((o for o in opts if o.strip().lower() == str(data["country"]).lower()), None)
                else:
                    sel = next(((k, rx) for lab_rx, k, rx in SELECT_RULES if re.search(lab_rx, lab, re.I)), None)
                    if sel:
                        key = sel[0] or "select"; want = next((o for o in opts if re.search(sel[1], o, re.I)), None)
                    elif key == "how_heard":
                        want = next((o for o in opts if re.search(r"linkedin", o, re.I)), None) or next((o for o in opts if re.search(r"job (?:board|portal|site)|career (?:site|website)|other|другое", o, re.I)), None)
                if want:
                    loc(page, f).select_option(label=want, timeout=2000); report["filled"].append((key, lab[:60]))
                elif f["required"]:
                    report["empty_required"].append((lab[:60], "select"))
                continue
            if f["value"].strip():
                continue                                         # уже заполнено
            key, val = pick_value(f["label"], f["context"], data, cover)
            if key in ONLY_IF_REQUIRED and not f["required"]:
                report["unknown"].append((shown[:60], f"{key}: необязательное, пропуск"))
                continue
            if f.get("combobox"):                                # выпадающий список: печатаем значение и берём подсказку
                sel = next(((k, rx) for lab_rx, k, rx in SELECT_RULES if re.search(lab_rx, lab, re.I)), None)
                if sel and not (key and val and key in ("country", "location")):
                    k2, want_rx = sel
                    el = loc(page, f)
                    try:
                        el.click(timeout=3000); page.wait_for_timeout(700)
                        lb = el.get_attribute("aria-controls")
                        box = page.locator(f"[id='{lb}']") if lb and page.locator(f"[id='{lb}']").count() else page.locator("[role=listbox]").last
                        pick = box.get_by_role("option", name=re.compile(want_rx, re.I)).first
                        if pick.count():
                            pick.click(timeout=3000); page.wait_for_timeout(300)
                            report["filled"].append((k2 or "select", shown[:60])); continue
                        page.keyboard.press("Escape")
                    except Exception:
                        try:
                            page.keyboard.press("Escape")
                        except Exception:
                            pass
                if key == "custom" and val:
                    el = loc(page, f)
                    try:
                        el.click(timeout=3000); page.wait_for_timeout(600)
                        lb = el.get_attribute("aria-controls")
                        box = page.locator(f"[id='{lb}']") if lb and page.locator(f"[id='{lb}']").count() else page.locator("[role=listbox]").last
                        pick = box.get_by_role("option", name=re.compile(val, re.I)).first
                        if not pick.count():
                            pick = page.get_by_role("option", name=re.compile(val, re.I)).first
                        if not pick.count():
                            el.type(val.split("|")[0][:20], delay=20); page.wait_for_timeout(700)
                            pick = page.get_by_role("option", name=re.compile(val, re.I)).first
                        if pick.count():
                            pick.click(timeout=3000); page.wait_for_timeout(300)
                            report["filled"].append(("custom", shown[:60])); continue
                    except Exception:
                        pass
                    el.fill(safe_val(val.split("|")[0][:25]), timeout=3000); page.wait_for_timeout(900)
                    page.keyboard.press("ArrowDown"); page.wait_for_timeout(200); page.keyboard.press("Enter")
                    report["filled"].append(("custom", shown[:60])); continue
                if key and val and (key in dict((k, 1) for _, k in YESNO_RULES) or key in ("country", "location", "how_heard")):
                    el = loc(page, f)
                    el.fill(safe_val(val.capitalize() if val.lower() in ("yes", "no") else val), timeout=3000)
                    page.wait_for_timeout(900)
                    page.keyboard.press("Enter")
                    report["filled"].append((key, shown[:60]))
                else:
                    (report["empty_required"] if f["required"] else report["unknown"]).append((shown[:60], f"список: {key or '?'}"))
                continue
            if key and val:
                el = loc(page, f)
                el.fill(safe_val(val, textarea=(f["tag"] == "textarea")), timeout=3000)
                report["filled"].append((key, shown[:60]))
                if key in ("location", "city", "country"):       # автокомплит: выбрать первую подсказку
                    page.wait_for_timeout(900)
                    try:
                        page.keyboard.press("ArrowDown"); page.keyboard.press("Enter")
                    except Exception:
                        pass
                continue
            (report["empty_required"] if f["required"] else report["unknown"]).append((shown[:60], key or "?"))
        except Exception as e:
            report["unknown"].append((shown[:60], f"{type(e).__name__}"))
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--profile", default=None)
    ap.add_argument("--headed", action="store_true", help="показать окно браузера и ждать, пока ты его закроешь")
    ap.add_argument("--submit", action="store_true", help="нажать Submit, если все обязательные поля заполнены")
    ap.add_argument("--geo", default="default", choices=["default", "alt"],
                    help="alt → локация/страна/телефон из блока alt_geo в yaml (например Tbilisi, Georgia)")
    ap.add_argument("--title", default="")
    ap.add_argument("--answer", action="append", default=[], help="ответ на нестандартный вопрос: 'regex подписи=текст' (можно несколько)")
    ap.add_argument("--force-captcha", action="store_true", help="жать Submit даже если на форме найдено слово captcha (невидимая reCAPTCHA обычно не мешает)")
    ap.add_argument("--company", default="")
    ap.add_argument("--again", action="store_true", help="отправить, даже если по этому URL уже была успешная отправка (по умолчанию дубли запрещены)")
    ap.add_argument("--max-seconds", type=int, default=180, help="общий лимит времени на одну форму")
    a = ap.parse_args()
    if not re.match(r"^https?://", a.url, re.I):
        print("СТОП: ссылка должна начинаться с http(s)://"); sys.exit(2)
    prof = get_profile(["x", "--profile", a.profile] if a.profile else ["x"])
    ypath = os.path.join(prof["dir"], "applicant.yaml")
    if not os.path.exists(ypath):
        print(f"СТОП: нет {ypath}"); sys.exit(2)
    data = yaml.safe_load(open(ypath, encoding="utf-8")) or {}
    data["custom_answers"] = list(data.get("custom_answers") or []) + [
        {"match": x.split("=", 1)[0], "value": x.split("=", 1)[1]} for x in a.answer if "=" in x]
    if a.geo == "alt":
        alt = data.get("alt_geo") or {}
        if not alt:
            print("СТОП: --geo alt, но в yaml нет блока alt_geo"); sys.exit(2)
        data.update({k: v for k, v in alt.items() if v})
        print(f"Гео: {data.get('location')} · {data.get('phone')}")
    cv = prof["cv"]
    if not os.path.exists(cv):
        print(f"СТОП: нет CV {cv}"); sys.exit(2)
    shots = os.path.join(prof["dir"], "apply_screens"); os.makedirs(shots, exist_ok=True)
    prev = already_sent(prof, a.url)
    if a.submit and prev and not a.again:
        print(f"СТОП: по этой ссылке уже была успешная отправка {prev}. Повтор только с --again."); sys.exit(16)
    start_host = host_of(a.url)
    deadline = time.time() + a.max_seconds

    def stop(code: int, msg: str, status: str = "blocked"):
        print(msg)
        try:
            page.screenshot(path=os.path.join(shots, f"{datetime.now():%Y%m%d_%H%M%S}_{status}.png"), full_page=True)
        except Exception:
            pass
        log_result(prof, a.url, status, code, msg)
        try:
            browser.close()
        except Exception:
            pass
        sys.exit(code)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not a.headed)
        ctx = browser.new_context(viewport={"width": 1280, "height": 1600}, locale="en-US", accept_downloads=False)
        page = ctx.new_page()
        page.on("dialog", lambda d: d.dismiss())                       # alert/confirm со страницы не должны вешать агента
        ctx.on("page", lambda np: np.close() if np != page else None)  # всплывающие окна закрываем, форму заполняем только в основной вкладке
        print(f"→ {a.url}")
        try:
            page.goto(a.url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            stop(9, f"СТОП: страница не загрузилась ({type(e).__name__}).", "error")
        page.wait_for_timeout(2500)
        if not domain_ok(page.url, start_host):
            stop(17, f"СТОП: редирект на чужой домен {host_of(page.url)}, форму не заполняю.")
        st = page_state(page.title() + " " + page.locator("body").inner_text()[:6000])
        if st:
            stop(st[0], f"СТОП: {st[1]}.")
        lang_en = is_english(page.title() + " " + page.locator("body").inner_text()[:600])
        tpl = data.get("cover_letter_en" if lang_en else "cover_letter_ru", "")
        company_part = (f" at {a.company}" if lang_en else f" в {a.company}") if a.company else ""
        cover = tpl.replace("{title}", a.title or ("this" if lang_en else "")).replace("{company_part}", company_part).strip()

        # форма спрятана за кнопкой Apply?
        if not page.locator("input[type=file]").count():
            try:
                cand = page.get_by_role("link", name=re.compile(r"^\s*apply", re.I)).or_(page.get_by_role("button", name=re.compile(r"^\s*apply", re.I)))
                if cand.count():
                    cand.first.click(timeout=3000); page.wait_for_timeout(2500)
            except Exception:
                pass
        if not page.locator("input[type=file]").count() and "ashbyhq.com" in a.url and not a.url.rstrip("/").endswith("/application"):
            page.goto(a.url.rstrip("/") + "/application", wait_until="domcontentloaded", timeout=45000); page.wait_for_timeout(2500)   # Ashby: форма на /application
        if not page.locator("input[type=file]").count() and "smartrecruiters.com" in a.url:
            try:
                page.get_by_role("link", name=re.compile(r"interested|apply", re.I)).first.click(timeout=4000); page.wait_for_timeout(3000)
            except Exception:
                pass
        try:                                             # cookie-баннер поверх формы
            cb = page.get_by_role("button", name=re.compile(r"^(?:allow all|accept all|accept|ok|agree|zustimmen|alle akzeptieren|принять)", re.I))
            if cb.count():
                cb.first.click(timeout=2000); page.wait_for_timeout(500)
        except Exception:
            pass
        form = page
        for _ in range(10):                              # форма может грузиться позже или сидеть в iframe (Greenhouse embed, Ashby, Pinpoint)
            if page.locator("input[type=file]").count():
                break
            found = None
            for fr in page.frames:
                try:
                    if fr != page.main_frame and fr.locator("input[type=file]").count():
                        found = fr; break
                except Exception:
                    continue
            if found:
                form = found; print(f"форма во фрейме: {found.url[:80]}"); break
            page.wait_for_timeout(1000)
        if not domain_ok(page.url, start_host) or (form != page and not domain_ok(form.url, start_host)):
            stop(17, f"СТОП: форма на чужом домене {host_of(form.url if form != page else page.url)}, не заполняю.")
        if not form.locator("input[type=file]").count():
            st = page_state(form.locator("body").inner_text()[:6000])
            if st:
                stop(st[0], f"СТОП: {st[1]}.")
            print("Форма отклика не найдена на странице (нет поля для резюме). Возможно, нужен логин или это не ATS.")
            log_result(prof, a.url, "noform", 3)
            page.screenshot(path=os.path.join(shots, f"{datetime.now():%Y%m%d_%H%M%S}_noform.png"), full_page=True)
            if a.headed:
                print("Окно открыто: заполни вручную, закрой окно, когда закончишь.")
                page.wait_for_event("close", timeout=0)
            browser.close(); sys.exit(3)

        if form.locator("input[type=password]:visible").count():
            stop(13, "СТОП: на форме поле пароля — это вход в аккаунт, а не отклик.")
        try:
            rep = fill_form(form, data, cv, cover)
        except Exception as e:
            stop(9, f"СТОП: ошибка при заполнении ({type(e).__name__}: {str(e)[:120]}).", "error")
        page.wait_for_timeout(800)
        if time.time() > deadline:
            stop(18, f"СТОП: превышен лимит времени {a.max_seconds} с.", "timeout")
        host = re.sub(r"^www\.", "", page.url.split("/")[2])
        shot = os.path.join(shots, f"{datetime.now():%Y%m%d_%H%M%S}_{host}.png")
        page.screenshot(path=shot, full_page=True)
        print(f"Заполнено: {len(rep['filled'])} полей, файлов: {rep['files']}, согласий: {rep['consent']}")
        for k, lab in rep["filled"]:
            print(f"   ✓ {k:18} ← {lab}")
        for lab, why in rep["empty_required"]:
            print(f"   ❗ обязательное пустое: {lab}  ({why})")
        for lab, why in rep["unknown"]:
            print(f"   · не распознано: {lab}  ({why})")
        for lab, why in rep.get("skipped", []):
            print(f"   ⛔ пропущено: {lab}  ({why})")
        print(f"Скриншот: {shot}")
        if CAPTCHA_RE.search(form.content()):
            print("⚠ На форме капча: автоотправка невозможна, дожми руками.")

        if a.submit:
            if rep["empty_required"]:
                print("СТОП: есть пустые обязательные поля, Submit не нажимаю. Запусти с --headed и дозаполни.")
                browser.close(); sys.exit(4)
            if CAPTCHA_RE.search(form.content()) and not a.force_captcha:
                browser.close(); sys.exit(5)
            body_before = form.locator("body").inner_text()[:6000]; url_before = page.url
            clicked = False
            for btn in form.locator("button, input[type=submit]").all():
                try:
                    txt = btn.inner_text(timeout=500) if btn.evaluate("e => e.tagName") != "INPUT" else (btn.get_attribute("value") or "")
                    if btn.is_visible() and SUBMIT_RE.search(txt or ""):
                        btn.click(timeout=5000); clicked = True; break
                except Exception:
                    continue
            if not clicked:
                stop(6, "Кнопка Submit не найдена.", "nosubmit")
            page.wait_for_timeout(5000)
            shot2 = os.path.join(shots, f"{datetime.now():%Y%m%d_%H%M%S}_{host}_after.png")
            page.screenshot(path=shot2, full_page=True)
            try:
                body = form.locator("body").inner_text()[:6000]
            except Exception:
                body = page.locator("body").inner_text()[:6000]
            url_after = page.url
            st = page_state(body)
            if st and st[0] in (14, 15):                                  # капча-челлендж или код из почты появились после Submit
                stop(st[0], f"⚠ После Submit: {st[1]}. Заявка не отправлена. Скриншот: {shot2}")
            done_now = bool(DONE_RE.search(body)) or bool(re.search(r"confirmation|success|thank", url_after, re.I))
            done_before = bool(DONE_RE.search(body_before))
            errs = [m.group(0) for m in FORM_ERROR_RE.finditer(body)][:3]
            if errs and not re.search(r"confirmation|success|thank", url_after, re.I):
                stop(7, f"⚠ Форма вернула ошибки после Submit: {'; '.join(errs)}. Скриншот: {shot2}", "failed")
            if done_now and (not done_before or url_after != url_before):
                print(f"✅ Отправлено. Подтверждение на странице. Скриншот: {shot2}")
                log_result(prof, a.url, "sent", 0)
            else:
                stop(7, f"⚠ Submit нажат, но подтверждения не вижу (текст «спасибо» был на странице и до отправки или не появился). Проверь скриншот: {shot2}", "unclear")
        elif a.headed:
            print("Окно открыто с заполненной формой: проверь, дозаполни и нажми Submit сам. Закрой окно, когда закончишь.")
            page.wait_for_event("close", timeout=0)
        browser.close()


if __name__ == "__main__":
    main()
