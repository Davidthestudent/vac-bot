"""
Персонализация отклика без Claude: по тексту вакансии подбираются 1-2 «крючка» —
заранее написанные предложения из реального опыта (resume.txt профиля), которые совпадают с задачами вакансии.

    from hooks import build_message, is_rf_or_office
    text = build_message(raw_text, title, company, contact_type, profile="pa")   # contact_type: telegram | email
                                                                                 # profile: pa (аналитика/DS) | ai (AI/LLM Engineer)

Правила текста: первая строка про вакансию, 1-2 предложения с конкретным совпадением и цифрой,
строка про резюме. Без «буду рад», без списков, без длинного тире. Локация не упоминается (решение 2026-11-20).
Все факты в HOOK_SETS взяты из profiles/<dir>/resume.txt — если резюме меняется, правь и крючки.
"""
import re

# (ключ, regex по тексту вакансии, вес, RU-предложение, EN-предложение)
# Вес: насколько сильный сигнал даёт совпадение. Крючок берётся, если regex нашёлся хотя бы раз.

# ── профиль pa: Product / Data Analyst, Data Scientist (profiles/product_analyst/resume.txt) ──
HOOKS_PA = [
    ("antifraud", r"антифрод|anti-?fraud|fraud|риск|risk|мошенни|скоринг|scoring", 5,
     "В PLATA вёл антифрод: CatBoost-модель снизила ложные алерты на 15%, дашборд мониторинга поднял precision с 15% до 25%.",
     "At PLATA I owned anti-fraud analytics: a CatBoost model cut false alerts by 15%, my monitoring dashboard raised precision from 15% to 25%."),
    ("llm", r"\bllm|nlp|gpt|генератив|generative|ai[- ]?agent|ии[- ]?агент|langchain|langgraph|rag\b|prompt|промпт|transformers?", 5,
     "Сейчас в AMEX HealthCare вывожу в прод LLM-классификацию на AI-агентах (85% точности) и сверку документов через Anthropic API.",
     "At AMEX HealthCare I ship an LLM/AI-agent classifier (85% accuracy) and document reconciliation on the Anthropic API."),
    ("ocr", r"\bocr\b|документооборот|распознаван|документ", 3,
     "В AMEX HealthCare собрал проверку документов на Azure OCR + SQL, она сэкономила команде 500+ часов ручной сверки.",
     "At AMEX HealthCare I built an Azure OCR + SQL document check that saved the team 500+ hours of manual work."),
    ("dashboard", r"дашборд|dashboard|superset|power ?bi|tableau|looker|datalens|metabase|визуализац|visuali[sz]|отч[её]тност|reporting", 3,
     "Дашборды собираю от SQL-витрины до визуализации: в PLATA мой дашборд в Superset стал рабочим инструментом антифрод-команды, знаю Power BI и Tableau.",
     "I build dashboards from SQL marts to visuals: at PLATA my Superset dashboard became the anti-fraud team's daily tool; Power BI and Tableau too."),
    ("monitoring", r"мониторинг|monitoring|алерт|alert|аномали|anomal|инцидент|incident", 3,
     "Строил мониторинг метрик с алертами в Slack на Python и SQL: деградация precision правил и аномалии ловились в реальном времени.",
     "I built metric monitoring with Slack alerts in Python and SQL: rule precision drops and anomalies were caught in real time."),
    ("ml", r"catboost|boosting|бустинг|xgboost|lightgbm|classif|классифик|predict|прогноз|forecast|machine learning|машинн\w+ обучен|\bml\b|модел[ьи]", 4,
     "ML в проде: no-show модель в Medvidi на CatBoost (ROC-AUC 0.82) снизила пропуски приёмов на 18%.",
     "ML in production: a CatBoost no-show model at Medvidi (ROC-AUC 0.82) cut missed appointments by 18%."),
    ("product", r"retention|churn|ltv|arpu|когорт|cohort|unit-?экономик|unit economics|воронк|funnel|продуктов\w+ (?:метрик|аналитик)|product (?:metrics|analytics)|a/?b|ab[- ]тест|эксперимент|experiment", 4,
     "Когорты, retention, воронки и A/B-тесты считаю руками в SQL и Python, эффект оцениваю через контрольные группы и CUPED.",
     "Cohorts, retention, funnels and A/B tests I do by hand in SQL and Python, with control groups and CUPED for effect estimation."),
    ("sql", r"\bsql\b|postgres|clickhouse|snowflake|bigquery|redshift|greenplum|\bdwh\b|витрин|data ?mart|хранилищ", 2,
     "SQL каждый день 4 года: PostgreSQL, Snowflake, витрины на dbt, тяжёлые запросы.",
     "SQL every day for 4 years: PostgreSQL, Snowflake, dbt marts, heavy queries."),
    ("pipelines", r"airflow|\bdbt\b|\betl\b|\belt\b|pipeline|пайплайн|spark|оркестрац", 2,
     "Пайплайны собирал на Airflow и dbt поверх Snowflake и PostgreSQL, от сырых данных до витрины дохожу сам.",
     "I build pipelines on Airflow and dbt over Snowflake and PostgreSQL, from raw data to a mart on my own."),
    ("automation", r"автоматизац|automation|n8n|workflow|zapier|make\.com|рутин", 3,
     "Автоматизация на Python и LLM это моя основная работа два года: в Medvidi и AMEX убирал ручные операции на сотни часов в месяц.",
     "Python and LLM automation has been my core work for two years: at Medvidi and AMEX I removed manual work worth hundreds of hours a month."),
    ("health", r"медицин|medical|health|клиник|clinic|пациент|patient|фарм|pharma|telemed", 3,
     "Домен знаком: почти 4 года в healthcare (Medvidi, AMEX HealthCare), от предсказания no-show пациентов до автоматизации медицинских документов.",
     "I know the domain: almost 4 years in healthcare (Medvidi, AMEX HealthCare), from predicting patient no-shows to automating medical documents."),
    ("fintech", r"финтех|fintech|банк|bank|платеж|платёж|payment|кредит|credit|lending|крипт|crypto|web3|трейдинг|trading|betting|беттинг|казино|casino|igaming", 3,
     "Два года в финтехе в Banco PLATA на стороне антифрода: модели, мониторинг правил, транзакционные данные.",
     "Two years in fintech at Banco PLATA on the anti-fraud side: models, rule monitoring, transactional data."),
    ("english", r"english|английск|international|международн|англоязычн|c1|b2\+?", 1,
     "Английский C1, последние два года работаю в англоязычной команде.",
     "English C1, the last two years in an English-speaking team."),
]
FALLBACK_PA = ("Data Scientist / Data Analyst, 4+ года: продуктовая аналитика, антифрод-модели в проде, LLM-автоматизация на Python и SQL.",
               "Data Scientist / Data Analyst, 4+ years: product analytics, anti-fraud models in production, LLM automation in Python and SQL.")

# ── профиль ai: AI / LLM / ML Engineer (profiles/ai_engineer/resume.txt, CV от 2026-11-23) ──
HOOKS_AI = [
    ("evals", r"\beval|оценк\w+ (?:качества|модел|ответ)|llm[- ]as[- ]a?[- ]?judge|judge|langfuse|langsmith|observab|наблюдаемост|hallucin|галлюцин|quality of (?:answers|outputs)|качеств\w+ (?:ответов|генерац)", 6,
     "В AMEX HealthCare веду evals продового AI-скрайба: LLM-as-judge в Langfuse (галлюцинации, пропущенные факты, маршрутизация полей), SQL-дашборды и алерты, точность judge-модели сверял с ревью врачей.",
     "At AMEX HealthCare I own evals for a production AI scribe: LLM-as-judge in Langfuse (hallucinations, missed facts, field routing), SQL dashboards and alerts, judge precision audited against clinician review."),
    ("rag", r"\brag\b|retrieval|vector|вектор|embedding|эмбеддинг|pgvector|pinecone|qdrant|weaviate|chroma|milvus|semantic search|семантическ\w+ поиск|knowledge base|баз\w+ знаний|поиск по документам", 6,
     "Собрал RAG-поиск по документам: чанкинг, gemini-embedding-001, pgvector, grounded-ответы; качество мерил через recall@k, MRR и латентность.",
     "I built RAG document search: chunking, gemini-embedding-001 embeddings, pgvector, grounded answers; measured recall@k, MRR and latency at each stage."),
    ("agents", r"agent|агент|langchain|langgraph|crewai|autogen|tool[- ]?calling|function calling|\bmcp\b|оркестрац|multi-?agent|мультиагент", 5,
     "Сделал LLM- и агентный классификатор операционных задач, точность выросла с 65% до 85%; агентов и tool calling собираю на Anthropic API и LangChain.",
     "I built an LLM and agent-based classifier for operational items, lifting accuracy from 65% to 85%; I build agents and tool calling on the Anthropic API and LangChain."),
    ("pipeline", r"pipeline|пайплайн|airflow|\bocr\b|документ|document|translation|перевод|summar|суммариз|extraction|извлечен|structured output|структурирован", 4,
     "Построил LLM-пайплайн для мультиязычных документов: Azure OCR, перевод, суммаризация и структурированная запись в систему (Anthropic API, Python, Airflow), он экономит 500+ часов в месяц.",
     "I built an LLM pipeline for multilingual documents: Azure OCR, translation, summarization and structured write-back (Anthropic API, Python, Airflow); it saves 500+ working hours a month."),
    ("models", r"a/?b|ab[- ]тест|latency|латентн|throughput|cost|стоимост|оптимизац|fine-?tun|файн-?тюн|дообуч|benchmark|бенчмарк|выбор модел|model selection", 4,
     "Кандидатные модели сравниваю A/B-тестами с трекингом латентности на генерацию: выбор модели по метрикам, а не на глаз.",
     "I compare candidate models with A/B tests and per-generation latency tracking: model choice by metrics, not by feel."),
    ("prompting", r"prompt|промпт|few-?shot|chain of thought|json schema|structured|схем\w+ ответ", 3,
     "Промпты и structured outputs в проде: после аудита judge-модели переписывал промпты и ужесточал схемы ответов, это измеримо подняло precision.",
     "Prompts and structured outputs in production: after auditing the judge model I rewrote prompts and tightened output schemas, with a measurable precision gain."),
    ("ml", r"catboost|boosting|бустинг|xgboost|lightgbm|classif|классифик|predict|прогноз|forecast|anomal|аномали|scikit|sklearn|pytorch|tensorflow", 3,
     "Классический ML тоже в проде: CatBoost-модели в антифроде PLATA (ложные алерты −15%) и предсказание no-show в Medvidi (ROC-AUC 0.82).",
     "Classical ML in production too: CatBoost models in anti-fraud at PLATA (false alerts −15%) and a no-show predictor at Medvidi (ROC-AUC 0.82)."),
    ("stack", r"\bpython\b|\bsql\b|postgres|docker|azure|\baws\b|\bgcp\b|fastapi|airflow|kubernetes|\bk8s\b|\bapi\b", 2,
     "Python и SQL каждый день 4+ года: PostgreSQL, pgvector, Airflow, Docker, Azure, REST API.",
     "Python and SQL every day for 4+ years: PostgreSQL, pgvector, Airflow, Docker, Azure, REST APIs."),
    ("product_ai", r"product manager|продакт|product owner|roadmap|роадмап|stakeholder|стейкхолдер|требован|discovery|метрик\w+ продукт", 3,
     "AI-фичи веду от идеи до прода: формулирую метрики качества с врачами и операционной командой, считаю эффект (500+ часов в месяц), приоритизирую по данным.",
     "I take AI features from idea to production: define quality metrics with clinicians and ops, quantify impact (500+ hours a month), prioritize on data."),
    ("health", r"медицин|medical|health|клиник|clinic|пациент|patient|фарм|pharma|telemed|clinical", 3,
     "Домен знаком: почти 4 года в healthcare (Medvidi, AMEX HealthCare), от предсказания no-show до AI-скрайба клинических визитов.",
     "I know the domain: almost 4 years in healthcare (Medvidi, AMEX HealthCare), from no-show prediction to an AI scribe for clinical visits."),
    ("fintech", r"финтех|fintech|банк|bank|платеж|платёж|payment|кредит|credit|lending|крипт|crypto|web3|трейдинг|trading|betting|беттинг|казино|casino|igaming|antifraud|антифрод|fraud", 3,
     "Два года в финтехе в Banco PLATA на стороне антифрода: модели, мониторинг правил, транзакционные данные.",
     "Two years in fintech at Banco PLATA on the anti-fraud side: models, rule monitoring, transactional data."),
    ("english", r"english|английск|international|международн|англоязычн|c1|b2\+?", 1,
     "Английский C1, два года работаю в англоязычной команде; учусь на B.Sc. Artificial Intelligence в JKU Linz.",
     "English C1, two years in an English-speaking team; B.Sc. Artificial Intelligence at JKU Linz."),
]
FALLBACK_AI = ("AI Engineer: LLM-пайплайны, RAG, агенты и evals в проде (Anthropic API, Langfuse, pgvector), до этого 4 года аналитики и ML на Python и SQL.",
               "AI Engineer: LLM pipelines, RAG, agents and evals in production (Anthropic API, Langfuse, pgvector), before that 4 years of analytics and ML in Python and SQL.")

HOOK_SETS = {
    "pa": ([(k, re.compile(rx, re.I), w, ru, en) for k, rx, w, ru, en in HOOKS_PA], FALLBACK_PA),
    "ai": ([(k, re.compile(rx, re.I), w, ru, en) for k, rx, w, ru, en in HOOKS_AI], FALLBACK_AI),
}

# Вакансии, куда писать бессмысленно: только РФ / гражданство РФ / офис без удалёнки
RF_RE = re.compile(r"гражданств\w* рф|гражданств\w* росси|только (?:из )?рф|только (?:из )?росси|кандидат\w* (?:из|в) рф|"
                   r"(?:в|на территории|из) рф\b|резидент\w* рф|локаци[яи](?: и гражданство)?\W{0,8}(?:рф|росси|москв)|(?:только|only) (?:москв|moscow)|удал[её]нн\w*[\s,]+(?:только\s+)?(?:по\s+)?(?:рф|росси\w*)\b|"
                   r"citizenship:?\s*(?:ru|russia)|russian citizenship|релокац\w+ в (?:рф|росси|москв)", re.I)
# «офис» как слово, а не «backoffice» / «гибридный поиск» / «Microsoft Office» / «office hours»
OFFICE_RE = re.compile(r"\bофис\w*|(?<!back)(?<!back-)(?<!microsoft )\boffice\b(?! hours)|\bгибрид(?!н\w* поиск)|\bhybrid\b(?! search)|\bon-?site\b", re.I)
REMOTE_RE = re.compile(r"удал[её]н|remote|из любой (?:точки|страны)|anywhere", re.I)
# Где офис/гибрид приемлем (ЕС + Швейцария/Норвегия, Кипр, Грузия, Сербия): такие посты не отсекаются, а помечаются
OFFICE_OK_GEO_RE = re.compile(
    r"австри|austria|\bvienna\b|\bвена\b|герман|german|\bberlin|берлин|munich|мюнхен|hamburg|гамбург|frankfurt|франкфурт|нидерланд|netherlands|"
    r"amsterdam|амстердам|бельги|belgium|brussels|брюссел|франци|\bfrance\b|\bparis\b|париж|испани|\bspain\b|madrid|мадрид|barcelona|барселон|"
    r"португал|portugal|lisbon|лиссабон|итали|\bitaly\b|\bmilan\b|милан|польш|poland|warsaw|варшав|krakow|краков|чехи|czech|prague|праг[аеу]|"
    r"словаки|slovak|венгри|hungary|budapest|будапешт|румыни|romania|bucharest|бухарест|болгари|bulgaria|\bsofia\b|софи[яи]\b|греци|greece|athens|афин|"
    r"литв|lithuania|vilnius|вильнюс|латви|latvia|\briga\b|\bрига|эстони|estonia|tallinn|таллин|финлянд|finland|helsinki|хельсинки|швеци|sweden|"
    r"stockholm|стокгольм|\bдани[яи]\b|denmark|copenhagen|копенгаген|ирланди|ireland|dublin|дублин|люксембург|luxembourg|мальт|malta|хорвати|croatia|"
    r"zagreb|загреб|словени|slovenia|ljubljana|любляна|швейцар|switzerland|zurich|цюрих|норвеги|norway|\boslo\b|осло|"
    r"кипр|cyprus|limassol|лимасол|nicosia|никоси|грузи|\bgeorgia\b|tbilisi|тбилиси|серби|serbia|belgrade|белград|\beu\b|\bес\b|европ|europe", re.I)

ROLE_HEAD_RE = re.compile(r"analyst|аналитик|scientist|science|сайентист|данных|engineer|инженер|developer|разработчик|\bai\b|\bml\b|llm|manager|менеджер", re.I)

SIGNATURE_RU = "Давид Зундуев\nTelegram: @dazunduev"
SIGNATURE_EN = "David Zunduev\nTelegram: @dazunduev"


# Пост соискателя (резюме), а не вакансия: такие попадают в таблицу, но карточек и откликов по ним нет
RESUME_RE = re.compile(
    r"#\s*(?:резюме|resume|cv|opentowork|open_to_work|ищуработу|ищу_работу|соискател\w*|jobseeker|job_seeker|lookingforjob|looking_for_job|candidate|кандидат)(?![a-zа-яё])|"
    r"ожидани\w* по (?:зарплате|зп|з/п)|желаем\w* (?:зарплат|зп)|\bобо мне\b|\babout me\b|рассматриваю (?:предложения|вакансии|удал)|"
    r"открыт\w* (?:к|для) (?:предложени|новы)|ищу (?:работу|проект|заказ|удал)|в поиске (?:работы|проект)|looking for (?:a )?(?:job|work|new opportunit|remote)|"
    r"open to (?:work|offers|new)|мо[её] резюме|my (?:cv|resume)\b|резюме (?:во вложении|прикрепл|по ссылке|в pdf)|готов (?:выйти|приступить|к собес)", re.I)


def is_resume(text: str) -> bool:
    return bool(RESUME_RE.search(text or ""))


def is_rf_or_office(text: str, office_ok_geo: bool = False) -> str | None:
    """Причина, почему вакансия не для нас, или None.
    office_ok_geo=True: офис/гибрид в ЕС, на Кипре, в Грузии или Сербии (OFFICE_OK_GEO_RE) не отсекается
    (см. office_note для пометки в карточке)."""
    if RF_RE.search(text):
        return "только РФ / гражданство РФ"
    if OFFICE_RE.search(text) and not REMOTE_RE.search(text):
        if office_ok_geo and OFFICE_OK_GEO_RE.search(text):
            return None
        return "офис/гибрид без удалёнки"
    return None


def office_note(text: str) -> str:
    """Короткая пометка для карточки: «офис/гибрид: Berlin», если удалёнка не упомянута, иначе пусто."""
    if not OFFICE_RE.search(text) or REMOTE_RE.search(text):
        return ""
    m = OFFICE_OK_GEO_RE.search(text)
    return f"офис/гибрид: {m.group(0)}" if m else "офис/гибрид"


def is_english(text: str) -> bool:
    return not re.search(r"[а-яА-ЯёЁ]", text or "")


def pick_hooks(text: str, lang: str, profile: str = "pa", limit: int = 2) -> list[str]:
    """1-2 самых сильных совпадения между вакансией и резюме. Балл = вес × число вхождений (до 3)."""
    hooks_c, _ = HOOK_SETS[profile]
    scored = []
    for key, rx, w, ru, en in hooks_c:
        n = len(rx.findall(text))
        if n:
            scored.append((w * min(n, 3), key, en if lang == "en" else ru))
    scored.sort(reverse=True)
    out, used = [], set()
    for score, key, sent in scored:
        if key in used:
            continue
        out.append(sent)
        used.add(key)
        if len(out) >= limit:
            break
    return out


def clean_title(title: str) -> str:
    title = re.sub(r"\[\s*([^\]]+?)\s*\]\([^)]*\)", r"\1", title or "")
    title = re.sub(r"https?://\S+", "", title)
    title = re.sub(r"^[^\w(]+", "", title).strip()
    title = re.split(r"\s+\|\s+|\s+(?:от|до)\s+\d|\s+\d{2,3}\s?\d{3}|\s+в\s+компани", title)[0]
    if " / " in title:
        # «ML Engineer (AI / LLM) / Bolder Apps» → «ML Engineer (AI / LLM)»: режем по « / » только вне скобок
        parts, head = title.split(" / "), ""
        for part in parts:
            head = part if not head else head + " / " + part
            if head.count("(") <= head.count(")"):
                break
        if ROLE_HEAD_RE.search(head):
            title = head
    title = re.sub(r"^(?:(?:открыта\s+)?вакансия[:\s]+|позиция[:\s]+|должность[:\s]+|position[:\s]+|(?:ищем|ищу|требуется|нужен|нужна)\s+)", "", title.strip(), flags=re.I)
    title = title.strip(" .,;:!…")
    return title[:1].upper() + title[1:]


def build_message(raw: str, title: str, company: str, contact_type: str = "telegram", profile: str = "pa") -> str:
    if profile not in HOOK_SETS:
        raise ValueError(f"hooks: нет набора крючков для профиля '{profile}' (есть: {', '.join(HOOK_SETS)})")
    company = "" if company is None or str(company).strip().lower() in ("", "nan", "none") else str(company).strip()
    if len(company) > 40 or re.search(r"[:*\n]|о проекте|о компании", company, re.I):
        company = ""      # в company попал кусок текста, а не название
    if not company:       # «Data Analyst в Grand Games» / «AI Engineer at Acme» — компания из заголовка
        m = re.search(r"\s(?:в|at|@)\s+([A-ZА-ЯЁ][\w&.'’\- ]{1,30}?)\s*(?:\(|$)", str(title or ""))
        if m:
            company = m.group(1).strip()
            title = str(title)[:m.start()].strip()      # компания уйдёт в company_part, в заголовке не дублируем
    title = clean_title(title)
    lang = "en" if is_english(title) and is_english(raw[:400]) else "ru"
    hooks = pick_hooks(raw, lang, profile)
    if not hooks:
        fb_ru, fb_en = HOOK_SETS[profile][1]
        hooks = [fb_en if lang == "en" else fb_ru]

    if contact_type == "email":
        if lang == "en":
            opening = f"Hello!\n\nI'm applying for the {title} role" + (f" at {company}" if company else "") + "."
            closing = "My CV is attached.\n\n" + SIGNATURE_EN
        else:
            opening = f"Здравствуйте!\n\nОткликаюсь на вакансию {title}" + (f" в {company}" if company else "") + "."
            closing = "Резюме во вложении.\n\n" + SIGNATURE_RU
    else:
        if lang == "en":
            opening = f"Hi! I'm reaching out about the {title} role" + (f" at {company}" if company else "") + "."
            closing = "My CV is attached."
        else:
            opening = f"Привет! Пишу по поводу вакансии {title}" + (f" в {company}" if company else "") + "."
            closing = "Резюме во вложении."

    body = " ".join(hooks)
    return f"{opening}\n\n{body}\n\n{closing}".replace("—", "-")


if __name__ == "__main__":
    # Предпросмотр текстов по таблице: python hooks.py [pa|ai] [N строк]
    import sys
    import pandas as pd
    from profiles import get_profile
    prof_key = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] in HOOK_SETS else "pa"
    prof = get_profile(["x", "--profile", prof_key])
    df = pd.read_excel(prof["xlsx"], dtype=str).fillna("")
    for _, r in df.head(int(sys.argv[2]) if len(sys.argv) > 2 else 5).iterrows():
        print("#" * 70, "\n", r["title"], "|", r["channel"], "|", r["posted_at"], "| skip:", is_rf_or_office(r["raw_text"]))
        print(build_message(r["raw_text"], r["title"], r["company"], profile=prof_key))
