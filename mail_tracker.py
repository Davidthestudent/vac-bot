"""
Трекер откликов по почте (Gmail IMAP, только чтение).

  python mail_tracker.py                     # последние 30 дней, пишет applications_mail.xlsx
  python mail_tracker.py --since 2026-06-01

Собирает: отправленные отклики (Bewerbung / Application / Отклик на вакансию), письма от ATS и компаний
(подтверждения, отказы, приглашения на интервью, офферы), группирует по переписке и по (компания, позиция),
определяет статус по последнему входящему письму. Учётные данные: EMAIL_FROM / EMAIL_PASSWORD из .env.
"""
import argparse, email, imaplib, os, re, sys, html as htmlmod
from datetime import datetime, timezone
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime, parseaddr
from urllib.parse import quote

import pandas as pd
from dotenv import load_dotenv

BASE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE, ".env"))
OUT_XLSX = os.path.join(BASE, "applications_mail.xlsx")     # общий для обоих профилей Давида (одна почта); в git не попадает
ME = (os.getenv("EMAIL_FROM") or "").lower()

# ── какие письма считаем перепиской по вакансиям ─────────────────────────────
SENT_APPLY_RE = re.compile(r"^(?:re:\s*)?(?:bewerbung|application:|отклик на вакансию|job opportunit|career opportunit|ihre bewerbung|job offer|application —)", re.I)
IN_SUBJECT_RE = re.compile(r"applic|bewerbung|candidat|kandidat|interview|gespr|einladung|absage|job offer|your journey|next step|update on|position|vacancy|recruit|hiring|\bstelle\b|отклик|вакансия|собеседован", re.I)
NOISE_SUBJECT_RE = re.compile(r"% off|%\*|offer ends|sale\b|shopping|rabatt|gutschein|nur heute|newsletter|veröffentlichte stellen|job alert|neue stellen|jobs for you|admission|webinar|anniversary|birthday|party|opening|jokerwochen|challenge could land|security code|verification code|confirm your email|password", re.I)
NOISE_DOMAIN_RE = re.compile(r"^(?:[\w.-]+@)?(?:news|newsletter|marketing|promo)\.|parfumdreams|linkedin|glassdoor|google\.com|jku\.at|myclubs|medvidi|indeed|xing\.com|stepstone|karriere\.at|jobs\.at|hokify|monster|jobs2web|yoox|ryanair|coursera|perplexity|bestsecret|xxxlutz|flypgs|topgolf|ibm\.com|amazon|apple\.com|paypal|uber\.com|bolt\.eu|wolt|notion|slack|github|credo\.ge|ma35|wien\.gv|printshop|intercom|facebook|instagram|telegram|tiktok|netflix|spotify|booking\.com|airbnb|revolut\.com/promo|udemy|datacamp|kaggle|medium\.com|substack", re.I)
ATS_DOMAIN_RE = re.compile(r"prospective|erecruiter|hirevue|workday|lever\.co|ashbyhq|greenhouse|smartrecruiters|teamtailor|recruitee|onlyfy|factorial|join\.com|successfactors|jobs2web|personio|pinpoint|gem\.com|alooba|jobgether|bamboohr|workable|breezy|icims|taleo|jobvite|rippling|dover|hirevue|talentlyft|homerun|softgarden|d\.vinci|dvinci|prescreen|hr4you|rexx|umantis|jobylon|welcometothejungle|otta|hiring\.cafe|hh\.ru|habr", re.I)

REJECT_RE = re.compile(r"leider|unfortunately|regret|not (?:be )?(?:moving|move|proceed|progress)|other candidates?|anderen? (?:kandidat|bewerber)|not the right match|nicht (?:weiter|berücksichtig|entsprochen|in die engere)|absage|decided (?:not|to (?:pursue|move forward|proceed|go) (?:with )?other)|won'?t be (?:moving|proceeding)|will not be (?:moving|proceeding|progressing)|not been successful|unsuccessful|не готовы|другого кандидата|другому кандидату|не подходит|position (?:has been|was|is) (?:filled|closed)|(?:bereits )?besetzt|we have decided|no longer (?:considering|available)|not selected|not to continue|nicht weiterverfolgen|abgeschlossen|deletion of your application", re.I)
OFFER_RE = re.compile(r"job offer|offer letter|vertragsangebot|arbeitsvertrag|dienstvertrag|contract offer|pleased to offer|would like to offer you|оффер|stellenzusage|\bzusage\b", re.I)
# «по email не принимаем, подайте через портал» — нужно действие
PORTAL_RE = re.compile(
    r"auf diesem weg|per e-?mail eingehende|e-?mail-?bewerbungen|online[- ]?portal|career[- ]?portal|karriere[- ]?portal|bewerb(?:er|ungs)[- ]?portal|online-?tool|nicht per (?:e-?mail|mail)|keine bewerbungen per (?:e-?mail|mail)|"
    r"not (?:able to |allowed to )?accept .{0,60}(?:e-?mail|email)|only accept applications submitted through|apply (?:officially )?(?:via|through|on) our|"
    r"über unser(?:e|en)? (?:online|karriere|bewerber|recruiting)|direkt über unser|bewerben sie sich (?:bitte )?(?:direkt )?über|bewirb dich (?:bitte )?(?:direkt )?über|"
    r"submit (?:your )?(?:documents|application) (?:via|through|on)", re.I)
CONSENT_RE = re.compile(
    r"(?:datenschutz|data protection|einwilligung|zustimmung|consent).{0,120}(?:bitte|please|benötigen|we would like|erinnerung|reminder|zustimmen|agree)|"
    r"(?:bitte|please|we would like).{0,120}(?:einwilligung|zustimmung|consent|datenschutz)", re.I)
AUTO_SUBJECT_RE = re.compile(r"automatic reply|automatische antwort|abwesenheit|out of office|auto-?reply|empfangsbest", re.I)
INTERVIEW_RE = re.compile(r"interview|gespräch|gesprach|einladung|calendly|assessment|test task|тестовое|coding challenge|case study|would like to (?:talk|meet|speak|invite)|book a (?:slot|time|call)|phone screen|intro(?:ductory)? call|kennenlernen|собеседован|созвон|schedule a (?:call|meeting|conversation)|video call|next round|second round|technical round|hackerrank|codility|take-home", re.I)
RECEIVED_RE = re.compile(r"thank you for (?:your |the )?(?:job )?applic|thanks for applying|received your applic|application (?:has been |was )?received|eingegangen|vielen dank für (?:ihre|deine) bewerbung|danke für (?:ihre|deine) bewerbung|we have received|successfully submitted|application was sent|bewerbung erhalten|erfolgreich (?:übermittelt|eingereicht)|получили ваш отклик|спасибо за отклик|confirmation of your application|application received|we've received", re.I)

# (регулярка по теме) -> поля title / company
SUBJECT_PATTERNS = [
    r"^bewerbung als (?P<title>.+?) bei (?P<company>.+)$",
    r"^application to (?P<title>.+?) position confirmed$",
    r"^thank you for applying to the (?P<title>.+?) position at (?P<company>.+)$",
    r"^(?P<company>.+?) - (?:ihre|deine) bewerbung für die position (?P<title>.+)$",
    r"^(?:ihre|deine) bewerbung bei (?P<company>.+?) [–-] vielen dank.*$",
    r"^(?:ihre|deine) bewerbung bei (?P<company>[\w&.-]+) (?P<title>.+\((?:m|w|f|d)/.+)$",
    r"^(?:ihre|deine) bewerbung (?:ist )?bei uns .*\| (?P<company>.+)$",
    r"^(?:ihre|deine) bewerbung (?:als |für die position |für die stelle |für |[–-] )(?P<title>.+?)(?: bei (?P<company>.+))?$",
    r"^(?:ihre|deine) bewerbung bei (?P<company>.+)$",
    r"^interview with (?P<company>.+)$",
    r"^application: (?P<title>.+?) at (?P<company>.+)$",
    r"^отклик на вакансию (?P<title>.+)$",
    r"^your application to (?P<title>.+?) - (?P<company>.+)$",
    r"^your application for (?P<title>.+?) at (?P<company>.+)$",
    r"^your (?P<company>[\w&.' ]+?) application to (?:req-\d+ )?(?P<title>.+)$",
    r"^your application[: ]+(?P<title>.+?), (?P<company>.+)$",
    r"^job application: (?P<title>.+?) at (?P<company>.+)$",
    r"^update on your application for the (?P<title>.+?) position(?: at (?P<company>.+))?$",
    r"^(?P<title>.+?) [–-] thank you for your application.*$",
    r"^your (?P<title>.+?) application$",
    r"^your application for position (?P<title>.+)$",
    r"^(?P<title>.+?) - confirmation of your application$",
    r"^(?:follow-up on |update on |an update on )?your application to (?P<company>.+)$",
    r"^your application to (?P<company>.+)$",
    r"^(?P<company>.+?) [-|] your application$",
    r"^(?P<company>.+?) application update$",
    r"^(?P<company>.+?) job application: .*$",
    r"^application [—-] (?P<title>.+)$",
    r"^(?P<company>[\w&.' ]+?) \| .*application.*$",
    r"^your journey to (?P<company>.+?): .*$",
]
SUBJECT_PATTERNS = [re.compile(p, re.I) for p in SUBJECT_PATTERNS]
PREFIX_RE = re.compile(r"^(?:(?:re|aw|wg|fwd?|fw|antw|sv|vs|automatic reply|automatische antwort)\s*:\s*)+", re.I)
SUFFIX_RE = re.compile(r"\s+-\s+david\s+zunduev\s*$", re.I)
COMPANY_ALIASES = {"redbull": "Red Bull", "xxxlgroup": "XXXLutz", "kern-partner": "KERN engineering careers", "erecruiter": "", "prospective": "", "your": "", "titoandfriends": "Tito and Friends"}
ROLE_IN_SUBJECT_RE = re.compile(r"\b((?:senior |junior |middle |lead |associate |expert )?(?:data|business|product|analytics|bi|antifraud|risk|financial|marketing|growth|ml|ai|machine learning|hr|sales)[\w &/*-]{0,50}?(?:analyst|scientist|engineer|developer|specialist|manager|architect|consultant)(?:\s*\([^)]{1,30}\))?)", re.I)
COMPANY_CLEAN_RE = re.compile(r"\b(?:recruiting|careers?|talent(?: team| acquisition)?|team|no-?reply|notifications?|hr|jobs|hiring|people|applications?|via .*)\b", re.I)
ZW = dict.fromkeys(map(ord, "​‌‍‎‏﻿­"), None)


def hdr(v) -> str:
    try:
        return str(make_header(decode_header(v or ""))).translate(ZW).replace("\r", "").replace("\n", " ").strip()
    except Exception:
        return (v or "").strip()


def body_text(msg) -> str:
    plain, html = "", ""
    for p in msg.walk():
        ct = p.get_content_type()
        if ct not in ("text/plain", "text/html") or p.get("Content-Disposition", "").startswith("attachment"):
            continue
        try:
            t = p.get_payload(decode=True).decode(p.get_content_charset() or "utf-8", "ignore")
        except Exception:
            continue
        if ct == "text/plain" and not plain:
            plain = t
        elif ct == "text/html" and not html:
            html = t
    t = plain or re.sub(r"<[^>]+>", " ", re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html, flags=re.S | re.I))
    t = htmlmod.unescape(t).translate(ZW)
    t = re.split(r"\n(?:>|On .+ wrote:|Am .+ schrieb|-{3,} ?Original|From: )", t, maxsplit=1)[0]     # без цитируемой истории
    return re.sub(r"\s+", " ", t).strip()


def classify(text: str, subject: str = "") -> str:
    if AUTO_SUBJECT_RE.search(subject):
        return "received" if RECEIVED_RE.search(text) or re.search(r"empfangsbest|erhalten|received", text, re.I) else "update"
    if PORTAL_RE.search(text):
        return "apply_via_portal"
    if REJECT_RE.search(text):
        return "rejected"
    if OFFER_RE.search(text):
        return "offer"
    if INTERVIEW_RE.search(text):
        return "interview"
    if CONSENT_RE.search(text):
        return "consent_needed"
    if RECEIVED_RE.search(text):
        return "received"
    return "update"


def first_link(text: str) -> str:
    m = re.search(r"https?://[^\s)>\"']+", text or "")
    return m.group(0).rstrip(".,") if m else ""


def parse_subject(subject: str) -> tuple[str, str]:
    s = re.sub(r"\s+", " ", subject.translate(ZW)).strip()
    s = SUFFIX_RE.sub("", PREFIX_RE.sub("", s)).replace(" bei der ", " bei ").replace(" bei dem ", " bei ").strip()
    for p in SUBJECT_PATTERNS:
        m = p.match(s)
        if m:
            d = m.groupdict()
            title, company = (d.get("title") or "").strip(" -–|"), (d.get("company") or "").strip(" -–|")
            title = re.sub(r"^(?:📑|🔹|📌|🔥|💼|⚡️|✅|👉)?\s*(?:\d+\.\s*)?(?:вакансия[:\s]+)?", "", title, flags=re.I).strip()
            if re.match(r"^(?:ist|wurde|bei uns|eingegangen|erhalten)", title, re.I):
                title = ""
            return title, company
    m = ROLE_IN_SUBJECT_RE.search(s)
    return (m.group(1).strip() if m else ""), ""


def company_from_sender(name: str, addr: str) -> str:
    dom = addr.split("@")[-1].lower()
    name = re.sub(r"^(?:your|dein|deine|ihr|ihre|the|das|team)\s+|\s+(?:team|recruiting|careers?|hr)$", "", name.strip(), flags=re.I)
    if ATS_DOMAIN_RE.search(dom) or dom.endswith("gmail.com") or dom.endswith("outlook.com"):
        n = COMPANY_CLEAN_RE.sub("", name).strip(" -|,.()")
        return n if len(n) > 1 and not re.search(r"@|\.(?:com|at|io|de)$", n) else ""
    parts = dom.split(".")
    label = parts[-2] if len(parts) >= 2 else parts[0]
    if label in ("co", "com", "org", "mail", "email", "career", "careers", "jobs", "hire", "talent", "reply", "ats", "noreply", "in", "eu", "us") and len(parts) >= 3:
        label = parts[-3]
    return COMPANY_ALIASES.get(label, label.capitalize())


def norm(s: str) -> str:
    s = re.sub(r"\(.*?\)|\bm/w/d\b|\bw/m/d\b|\bf/m/x\b|\bm/f/d\b|\ball genders\b|\*in\b|:in\b", " ", s.lower())
    return re.sub(r"[^a-zа-я0-9äöüß]+", " ", s).strip()


def gmail_link(message_id: str) -> str:
    mid = (message_id or "").strip("<> ")
    return f"https://mail.google.com/mail/u/0/#search/rfc822msgid:{quote(mid, safe='')}" if mid else ""


class Mail:
    def __init__(self):
        self.M = imaplib.IMAP4_SSL("imap.gmail.com")
        self.M.login(os.getenv("EMAIL_FROM"), os.getenv("EMAIL_PASSWORD"))

    def select(self, box):
        self.M.select(f'"{box}"', readonly=True)

    def search(self, crit) -> list[bytes]:
        t, d = self.M.search(None, crit)
        return d[0].split() if d and d[0] else []

    def fetch_headers(self, ids: list[bytes]) -> list[dict]:
        out = []
        for i in range(0, len(ids), 100):
            t, data = self.M.fetch(b",".join(ids[i:i + 100]), "(X-GM-THRID X-GM-MSGID BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)])")
            for part in data:
                if not isinstance(part, tuple):
                    continue
                meta = part[0].decode(errors="ignore")
                thrid = re.search(r"X-GM-THRID (\d+)", meta)
                seq = re.match(r"(\d+)", meta)
                m = email.message_from_bytes(part[1])
                name, addr = parseaddr(hdr(m["From"]))
                date = None
                try:
                    date = parsedate_to_datetime(m["Date"])
                    if date.tzinfo is None:
                        date = date.replace(tzinfo=timezone.utc)
                except Exception:
                    pass
                out.append({"seq": seq.group(1) if seq else "", "thrid": thrid.group(1) if thrid else "", "from_name": name, "from": addr.lower(),
                            "to": hdr(m["To"]), "subject": hdr(m["Subject"]), "date": date, "message_id": hdr(m["Message-ID"])})
        return out

    def fetch_body(self, seq: str) -> str:
        t, data = self.M.fetch(seq.encode(), "(BODY.PEEK[])")
        for part in data:
            if isinstance(part, tuple):
                return body_text(email.message_from_bytes(part[1]))
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default=(datetime.now() - __import__("datetime").timedelta(days=30)).strftime("%Y-%m-%d"), help="по умолчанию последние 30 дней")
    a = ap.parse_args()
    since = datetime.strptime(a.since, "%Y-%m-%d").strftime("%d-%b-%Y")

    mail = Mail()
    # 1. отправленные отклики
    mail.select("[Gmail]/Sent Mail")
    sent = [h for h in mail.fetch_headers(mail.search(f"SINCE {since}")) if SENT_APPLY_RE.search(h["subject"])]
    print(f"Отправленных откликов: {len(sent)}", flush=True)

    # 2. входящие по вакансиям
    mail.select("[Gmail]/All Mail")
    kw = ["Bewerbung", "applic", "interview", "Gespr", "candidate", "position", "Absage", "Kandidat", "Einladung", "Vorstellungs", "offer", "recruit", "hiring", "vacancy", "journey", "next step"]
    crit = " ".join(["OR"] * (len(kw) - 1)) + " " + " ".join(f'SUBJECT "{k}"' for k in kw)
    allh = mail.fetch_headers(mail.search(f"SINCE {since} {crit}"))
    incoming = [h for h in allh if h["from"] != ME and IN_SUBJECT_RE.search(h["subject"]) and not NOISE_SUBJECT_RE.search(h["subject"])
                and not NOISE_DOMAIN_RE.search(h["from"])]
    print(f"Входящих писем по вакансиям: {len(incoming)}", flush=True)

    # 3. полные переписки по thread id
    thrids = {h["thrid"] for h in sent + incoming if h["thrid"]}
    threads: dict[str, list[dict]] = {}
    for n, t in enumerate(sorted(thrids), 1):
        msgs = mail.fetch_headers(mail.search(f"X-GM-THRID {t}"))
        for m in msgs:
            m["outgoing"] = m["from"] == ME
            if not m["outgoing"]:
                m["body"] = mail.fetch_body(m["seq"])[:3000]
                m["status"] = classify(m["subject"] + " " + m["body"], m["subject"])
        threads[t] = sorted([m for m in msgs if m["date"]], key=lambda m: m["date"])
        if n % 50 == 0:
            print(f"  переписок обработано: {n}/{len(thrids)}", flush=True)
    print(f"Переписок: {len(threads)}", flush=True)

    # 4. карточка на переписку
    cards = []
    for t, msgs in threads.items():
        if not msgs:
            continue
        subj_src = next((m for m in msgs if not m["outgoing"]), msgs[0])
        title, company = parse_subject(subj_src["subject"])
        if not title or not company:
            for m in msgs:
                t2, c2 = parse_subject(m["subject"])
                title, company = title or t2, company or c2
        first_in = next((m for m in msgs if not m["outgoing"]), None)
        first_out = next((m for m in msgs if m["outgoing"]), None)
        if not title and first_in:
            mb = re.search(r"position\s*:\s*(.+?)(?:\s+estimated|\s+duration|$)", first_in["body"][:600], re.I) or ROLE_IN_SUBJECT_RE.search(first_in["body"][:600])
            title = (mb.group(1).strip(' "“”') if mb else "")[:90]
        company = COMPANY_ALIASES.get(company.lower(), company)
        if not company:
            if first_in:
                company = company_from_sender(first_in["from_name"], first_in["from"])
            elif first_out:
                _, to_addr = parseaddr(first_out["to"])
                company = company_from_sender("", to_addr)
        status, status_at = ("applied", None)
        for m in msgs:
            if m["outgoing"]:
                continue
            s = m["status"]
            if s in ("rejected", "offer", "apply_via_portal") or (s == "interview" and status != "offer") \
                    or (s == "consent_needed" and status in ("applied", "update", "received")) or (s == "received" and status in ("applied", "update")):
                status, status_at = s, m["date"]
            elif s == "update" and status == "applied":
                status, status_at = "update", m["date"]
        last = msgs[-1]
        last_in = next((m for m in reversed(msgs) if not m["outgoing"]), None)
        contact = first_in["from"] if first_in else (parseaddr(first_out["to"])[1] if first_out else "")
        days_silent = (datetime.now(timezone.utc) - last["date"]).days
        action = {"apply_via_portal": "подать через портал", "consent_needed": "дать согласие на обработку данных",
                  "interview": "интервью / тест", "offer": "оффер"}.get(status, "")
        if not action and status in ("applied", "received", "update") and days_silent >= 10:
            action = "напомнить о себе"
        portal_link = first_link(next((m["body"] for m in reversed(msgs) if not m["outgoing"] and m["status"] == "apply_via_portal"), ""))
        cards.append({
            "applied_at": msgs[0]["date"].strftime("%Y-%m-%d"),
            "company": company, "title": title, "status": status,
            "last_update": last["date"].strftime("%Y-%m-%d"),
            "last_from": "me" if last["outgoing"] else last["from"],
            "days_silent": days_silent,
            "action": action,
            "portal_link": portal_link,
            "messages": len(msgs), "incoming": sum(1 for m in msgs if not m["outgoing"]),
            "contact_email": contact,
            "source": "sent" if first_out and (not first_in or first_out["date"] <= first_in["date"]) else ("ats" if ATS_DOMAIN_RE.search(contact) else "reply"),
            "subject": subj_src["subject"][:120],
            "last_incoming_snippet": (last_in["body"][:250] if last_in else ""),
            "gmail_link": gmail_link(last["message_id"]),
        })

    # 5. объединить переписки одной вакансии (одинаковые компания + позиция)
    df = pd.DataFrame(cards)
    df["_key"] = [f"{norm(c).split(' ')[0]}|{norm(t)}" if c and t else f"thread{i}" for i, (c, t) in enumerate(zip(df["company"], df["title"]))]
    prio = {"offer": 7, "interview": 6, "apply_via_portal": 5, "consent_needed": 4, "rejected": 3, "received": 2, "update": 1, "applied": 0}
    rows = []
    for k, g in df.groupby("_key", sort=False):
        g = g.sort_values("last_update")
        r = g.iloc[-1].to_dict()
        r["applied_at"] = g["applied_at"].min()
        r["messages"], r["incoming"] = int(g["messages"].sum()), int(g["incoming"].sum())
        # статус: последний по времени среди «сильных», отказ не перекрывается подтверждением
        strong = g[g["status"].isin(["rejected", "offer", "interview", "apply_via_portal", "consent_needed"])]
        if len(strong):
            top = strong.sort_values("last_update").iloc[-1]
            r["status"], r["action"], r["portal_link"] = top["status"], top["action"], top["portal_link"]
        rows.append(r)
    out = pd.DataFrame(rows).drop(columns="_key")
    out["_p"] = out["status"].map(prio)
    out = out.sort_values(["last_update"], ascending=False).drop(columns="_p")

    with pd.ExcelWriter(OUT_XLSX, engine="openpyxl") as xw:
        out.to_excel(xw, sheet_name="Applications", index=False)
        out[out["action"] != ""].sort_values(["status", "days_silent"], ascending=[True, False]).to_excel(xw, sheet_name="Action needed", index=False)
        out[out["status"].isin(["interview", "offer"])].to_excel(xw, sheet_name="Active", index=False)
        pd.DataFrame([{"company": c["company"], "title": c["title"], "status": c["status"], "last_update": c["last_update"], "subject": c["subject"], "gmail_link": c["gmail_link"]} for c in cards]).to_excel(xw, sheet_name="Threads", index=False)
        for ws in xw.sheets.values():
            ws.freeze_panes = "A2"; ws.auto_filter.ref = ws.dimensions
            for col in ws.columns:
                h = str(col[0].value or "")
                ws.column_dimensions[col[0].column_letter].width = {"subject": 50, "last_incoming_snippet": 70, "gmail_link": 30, "title": 40, "company": 24, "contact_email": 30, "action": 28, "portal_link": 30}.get(h, 13)
    print(f"\n{os.path.basename(OUT_XLSX)}: {len(out)} откликов")
    print(out["status"].value_counts().to_string())
    print(f"Требуют действия: {(out['action'] != '').sum()}")
    mail.M.logout()


if __name__ == "__main__":
    main()
