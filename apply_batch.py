"""
apply_batch.py — пакетный прогон apply_web.py --submit по ссылкам из applications_<key>.xlsx (только поддерживаемые ATS).
  python apply_batch.py --profile ai [--limit 20] [--dry]
Результат каждой ссылки пишется в profiles/<dir>/apply_batch.log; успешные отклики помечаются applied в vacancies.xlsx.
"""
import os
import re
import subprocess
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import responder as r   # noqa: E402
import hooks            # noqa: E402
import watch as w       # noqa: E402

ATS = re.compile(r"greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com|smartrecruiters\.com|jobvite\.com|bamboohr\.com|recruitee\.com|"
                 r"personio|join\.com|teamtailor|breezy\.hr|homerun\.co|rippling\.com|dover\.com", re.I)
LIMIT = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 30
DRY = "--dry" in sys.argv
KEY = r.PROFILE["name_key"]
APPS = os.path.join(r.PROFILE["dir"], f"applications_{KEY}.xlsx")
LOG = os.path.join(r.PROFILE["dir"], "apply_batch.log")
STATUS = {0: "✅ отправлено", 3: "нет формы на странице", 4: "пустые обязательные поля", 5: "капча", 6: "нет кнопки Submit", 7: "Submit нажат, подтверждения нет", 2: "нет данных/CV"}

apps = pd.read_excel(APPS, dtype=str).fillna("")
todo = apps[(apps["контакт"] == "") & apps["ссылка на отклик"].str.contains(ATS)].head(LIMIT)
print(f"{KEY}: ссылок на поддерживаемых ATS: {len(todo)}" + (" (dry)" if DRY else ""))
log = open(LOG, "a", encoding="utf-8")
done = 0
for _, row in todo.iterrows():
    url, title, company, post = row["ссылка на отклик"], row["вакансия"], row["компания"], row["пост"]
    raw = ""
    try:
        src = pd.read_excel(r.PROFILE["xlsx"], dtype=str).fillna("")
        hit = src[src["post_link"] == post]
        raw = hit["raw_text"].iloc[0] if len(hit) else ""
        if len(hit) and hit["applied_at"].iloc[0]:
            print(f"  – уже applied: {title[:50]}"); continue
    except Exception:
        pass
    geo = "alt" if w.ALT_GEO_RE.search(raw) and not w.EU_GEO_RE.search(raw) else "default"
    cmd = [sys.executable, "apply_web.py", url, "--profile", KEY, "--geo", geo, "--title", hooks.clean_title(title), "--company", company] + ([] if DRY else ["--submit"])
    t0 = datetime.now()
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=os.path.dirname(os.path.abspath(__file__)))
        code, out = res.returncode, (res.stdout + res.stderr)
    except subprocess.TimeoutExpired:
        code, out = 99, "timeout 240s"
    status = STATUS.get(code, f"ошибка (код {code})")
    missing = [l.strip() for l in out.splitlines() if "обязательное пустое" in l][:4]
    print(f"  {status:32} | {title[:48]:48} | {url[:70]}")
    for m_ in missing:
        print(f"        {m_[:110]}")
    log.write(f"[{t0:%Y-%m-%d %H:%M}] {status} | {title} | {url}\n" + "".join("    " + l + "\n" for l in out.splitlines()[-12:]))
    log.flush()
    if code == 0 and not DRY:
        w.mark_applied(post, url[:120]); done += 1
print(f"итого отправлено: {done} из {len(todo)}")
