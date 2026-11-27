"""
export_applications.py — таблица «куда откликаться» для любого профиля: profiles/<dir>/applications_<key>.xlsx
  python export_applications.py --profile ai [--days 14] [--min-eur 0]
  python export_applications.py --profile po --min-eur 5000 --days 30
Берёт vacancies.xlsx профиля, оставляет целевые роли без резюме соискателей и «только РФ», ещё без отклика
(applied_at пусто, контакт не использован ни в одном профиле Давида), с контактом или ссылкой на отклик; для po
дополнительно убирает строительных/ассистентских «project manager»; --min-eur N отбрасывает явно низкую зарплату (0 = не фильтровать).
"""
import re
import sys

import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

import responder as r   # noqa: E402
import hooks            # noqa: E402
import watch as w       # noqa: E402

KEY = r.PROFILE["name_key"]
MIN_EUR = int(sys.argv[sys.argv.index("--min-eur") + 1]) if "--min-eur" in sys.argv else (5000 if KEY == "po" else 0)
DAYS = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else (30 if KEY == "po" else 14)
OUT = r.PROFILE["dir"] + f"/applications_{KEY}.xlsx"

SKIP_TITLE = re.compile(r"строител|construction|residential|low voltage|слаботоч|ассистент|assistant|coordinator|координатор|"
                        r"accounting|бухгалт|резиденц|аккаунт[- ]менеджер|account manager", re.I)
EXCL_CONTACT = {"daily", "peersmedia"}
PO_ONLY = KEY == "po"
RATE = {"usd": 0.92, "$": 0.92, "eur": 1.0, "€": 1.0, "gbp": 1.15, "£": 1.15, "rub": 0.0105, "₽": 0.0105, "руб": 0.0105,
        "kzt": 0.0018, "₸": 0.0018, "тенге": 0.0018, "pln": 0.23, "zł": 0.23, "byn": 0.28, "uah": 0.022, "грн": 0.022}
NUM = r"(\d{1,3}(?:[  .,]\d{3})+|\d+(?:[.,]\d+)?)\s*(k|к|тыс\.?|m|млн|million)?"
CUR = r"(usd|eur|gbp|rub|kzt|pln|byn|uah|руб\.?|тенге|грн|zł|\$|€|£|₽|₸)"
PAT = re.compile(rf"(?:{CUR}\s*{NUM})|(?:{NUM}\s*{CUR})", re.I)


def monthly_eur(text: str) -> float | None:
    """Максимальная сумма в тексте в евро в месяц; годовые (≥25k) делятся на 12; суммы <1000, с M/B/млн и «за задачу/час» не считаются зарплатой."""
    vals = []
    for m in PAT.finditer(text or ""):
        g = m.groups()
        cur = (g[0] or g[5] or "").lower().rstrip("."); num = g[1] or g[3]; mult = (g[2] or g[4] or "").lower()
        if not cur or not num:
            continue
        n = float(re.sub(r"[  .,]", "", num)) if re.search(r"[  .,]\d{3}\b", num) else float(num.replace(",", "."))
        if mult in ("m", "млн", "million"):
            continue                                   # выручка/инвестиции, не зарплата
        if mult:
            n *= 1000
        eur = n * RATE.get(cur, 1.0)
        if cur in ("rub", "₽", "руб", "kzt", "₸", "тенге") and n < 1000:
            eur = n * 1000 * RATE[cur]
        if eur >= 25000:
            eur /= 12
        tail = (text[m.end():m.end() + 3] or "").lower()
        if tail[:1] in ("m", "b") or tail.startswith(("млн", "млрд")):
            continue                                   # «$980M», «$17.3B» — инвестиции и оценка, не зарплата
        if re.search(r"/\s*(?:task|hour|hr|час|день|day)", text[m.end():m.end() + 12], re.I):
            continue                                   # «$500/task», «$40/hour» — не месячная ставка
        if 1000 <= eur <= 60000:                       # меньше 1000 €/мес у PM не бывает: мусор из текста
            vals.append(eur)
    return max(vals) if vals else None


def build() -> pd.DataFrame:
    df = pd.read_excel(r.PROFILE["xlsx"], dtype=str).fillna("")
    df["dt"] = pd.to_datetime(df["posted_at"], errors="coerce")
    df = df[df["dt"] >= pd.Timestamp.now() - pd.Timedelta(days=DAYS)].sort_values("dt", ascending=False)
    used = {str(c).strip().lower() for c in df["contact_used"] if str(c).strip()}
    used |= set(r.sibling_email_contacts())                     # email, на которые уже писали из соседнего профиля
    rows, seen, low = [], set(), []
    for _, row in df.iterrows():
        d = row.to_dict(); t = d["raw_text"]
        if d["applied_at"]:
            continue
        if not r.is_target_role(d["title"]) or hooks.is_resume(t) or (PO_ONLY and SKIP_TITLE.search(d["title"])):
            continue
        if hooks.is_rf_or_office(t, True):
            continue
        c = w.find_contact(d)
        contact = "" if not c or c[1].lower() in EXCL_CONTACT else (("@" + c[1]) if c[0] == "telegram" else c[1])
        if contact and contact.lower() in used:
            continue                                            # этому человеку/адресу уже писали
        apply = d["apply_link"] if d["apply_link"] and not d["apply_link"].startswith("https://t.me/") else ""
        if not contact and not apply:
            continue
        title = re.sub(r"[*_#]", "", d["title"]).strip()[:90]
        key = (title.lower()[:40], contact.lower() or apply.lower()[:60])
        if key in seen:
            continue
        seen.add(key)
        eur = monthly_eur(d["salary"]) if d["salary"] else None
        if eur is None:
            eur = monthly_eur(t[:1500])
        if eur is not None and eur < MIN_EUR:
            low.append((title[:45], d["salary"] or "из текста", round(eur)))
            continue
        office = hooks.office_note(t)
        fmt = re.search(r"(?i)(?:формат(?: работы)?|format|локация|location|📍)\s*[:：]?\s*([^\n]{3,50})", t)
        geo = re.sub(r"\*+", "", office or (fmt.group(1).strip(" *_") if fmt else ""))[:50]
        if not geo and re.search(r"remote|удал[её]н", t, re.I):
            geo = "удалённо"
        rows.append({"дата": d["posted_at"][:10], "вакансия": title, "компания": d["company"][:30], "формат / гео": geo,
                     "контакт": contact, "ссылка на отклик": apply, "пост": d["post_link"], "канал": d["channel"],
                     "зп": d["salary"][:25] or (f"≈{round(eur)} €/мес" if eur else ""), "статус": ""})
    print(f"убрано по зарплате < {MIN_EUR} €/мес: {len(low)}")
    for t, s, e in low[:40]:
        print(f"  − {t:45} | {s[:26]:26} ≈ {e} €/мес")
    return pd.DataFrame(rows)


def save(out: pd.DataFrame):
    out.to_excel(OUT, index=False)
    wb = load_workbook(OUT); ws = wb.active; ws.title = f"{KEY} отклики"
    for col, wd in {"A": 11, "B": 52, "C": 22, "D": 30, "E": 24, "F": 45, "G": 36, "H": 20, "I": 16, "J": 14}.items():
        ws.column_dimensions[col].width = wd
    for c in ws[1]:
        c.font = Font(bold=True); c.fill = PatternFill("solid", fgColor="DDEBF7")
    for rowc in ws.iter_rows(min_row=2):
        for c in rowc:
            c.alignment = Alignment(wrap_text=True, vertical="top")
            if c.column_letter in ("F", "G") and isinstance(c.value, str) and c.value.startswith("http"):
                c.hyperlink = c.value; c.font = Font(color="0563C1", underline="single")
            if c.column_letter == "E" and isinstance(c.value, str) and c.value.startswith("@"):
                c.hyperlink = "https://t.me/" + c.value[1:]; c.font = Font(color="0563C1", underline="single")
    ws.freeze_panes = "B2"; ws.auto_filter.ref = ws.dimensions
    wb.save(OUT)


if __name__ == "__main__":
    out = build()
    save(out)
    print(f"{OUT}: {len(out)} строк | с контактом {(out['контакт'] != '').sum()} | только форма {((out['контакт'] == '') & (out['ссылка на отклик'] != '')).sum()}")
