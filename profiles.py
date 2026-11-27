"""
Профили для vac_bot.py / responder.py / watch.py / find_channels.py.

  python vac_bot.py --profile pa     → Product Analyst / Data Analyst / Data Scientist    profiles/product_analyst/
  python vac_bot.py --profile ai     → AI / LLM / ML Engineer, AI Product Manager         profiles/ai_engineer/

Без флага берётся `pa` (можно задать переменной окружения VAC_PROFILE). `default` — старое имя профиля `pa`.

Каждый профиль живёт в своей папке profiles/<dir>/ и полностью изолирован:
  channels.txt        список Telegram-каналов (строки с # — комментарии; слово `ocr` включает OCR скриншотов)
  state.json          последний прочитанный пост по каждому каналу (vac_bot.py)
  watch_state.json    то же для наблюдателя watch.py
  vacancies.xlsx      таблица вакансий + отметки откликов (applied_at, contact_used, notes)
  web_vacancies.xlsx  вакансии с сайтов и ручного поиска (ведётся вручную / агентами)
  resume.txt          текст резюме: факты для текста отклика
  *.pdf               CV, которое прикладывается к каждому отклику
  message_template.txt шаблон отклика (ai, hr, po; у pa текст собирает hooks.py)
  channel_scores.json, channel_candidates.json, channels_core.txt  служебные файлы find_channels.py / watch.py

Telegram-сессии лежат в sessions/ и в git не попадают.
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROFILES_DIR = os.path.join(BASE_DIR, "profiles")
SESSIONS_DIR = os.path.join(BASE_DIR, "sessions")


def _s(name: str) -> str:
    return os.path.join(SESSIONS_DIR, name)


def _files(dir_name: str, cv: str) -> dict:
    """Стандартный набор путей внутри папки профиля."""
    d = os.path.join(PROFILES_DIR, dir_name)
    return {
        "dir": d,
        "channels_file": os.path.join(d, "channels.txt"),
        "core_channels_file": os.path.join(d, "channels_core.txt"),
        "state_file": os.path.join(d, "state.json"),
        "watch_state_file": os.path.join(d, "watch_state.json"),
        "xlsx": os.path.join(d, "vacancies.xlsx"),
        "web_xlsx": os.path.join(d, "web_vacancies.xlsx"),
        "resume": os.path.join(d, "resume.txt"),
        "cv": os.path.join(d, cv),
        "channel_scores": os.path.join(d, "channel_scores.json"),
        "channel_candidates": os.path.join(d, "channel_candidates.json"),
    }


# Инженерные data-роли исключены из обоих профилей Давида (решение 2026-10): Data Engineer, Data Architect, ETL/DWH.
_DATA_ENG_SKIP_ROLES = [
    "data engineer", "data engineering", "инженер данных", "дата-инженер", "дата инженер", "data инженер",
    "инженер по данным", "data architect", "дата-архитектор", "etl developer", "etl engineer", "dwh engineer",
    "dwh developer", "big data engineer", "data platform engineer",
]
_DATA_ENG_SKIP_RE = (
    r"data[\s-]*engineer|инженер\w* данных|дата.?инженер|data.?инженер|инженер\w* по данным|"
    r"data[\s-]*architect|дата.?архитектор|etl[\s-]*(?:developer|engineer|разработчик)|"
    r"dwh[\s-]*(?:developer|engineer|разработчик)|big data engineer|data platform engineer"
)


PROFILES: dict[str, dict] = {
    # ── Product / Data Analyst, Data Scientist ───────────────────────
    "pa": {
        **_files("product_analyst", "cv.pdf"),
        "label": "Product / Data Analyst",
        "hooks": "pa",                       # набор «крючков» в hooks.py
        "keywords": [                        # префильтр поста (подстрока, без регистра)
            "data scientist", "data science", "data analyst", "bi analyst",
            "product analyst", "growth analyst", "marketing analyst",
            "quantitative analyst", "research analyst", "reporting analyst",
            "аналитик данных", "дата аналитик",
            "аналитик", "вакансия", "ищем", "hiring", "we are looking",
        ],
        "target_roles": [                    # responder/watch: роль в заголовке, по которой пишем
            "data analyst", "data scientist", "data science", "bi analyst", "business intelligence analyst",
            "product analyst", "quantitative analyst", "reporting analyst", "growth analyst", "marketing analyst",
            "аналитик данных", "дата аналитик", "дата-аналитик", "продуктовый аналитик", "исследователь данных",
            "дата сайентист", "data сайентист", "аналитик bi", "bi-аналитик",
        ],
        "skip_roles": [
            "business analyst", "system analyst", "systems analyst",
            "бизнес-аналитик", "системный аналитик", "бизнес аналитик",
            *_DATA_ENG_SKIP_ROLES,
            # ML/AI-инженерия — это профиль `ai`, здесь только аналитика и DS
            "ml engineer", "machine learning engineer", "mlops", "ml-инженер", "ml инженер", "analytics engineer",
            "bi developer", "bi-разработчик", "bi разработчик", "data lead", "data manager", "head of data",
            "data platform", "data team lead",
        ],
        # заголовок с такой ролью отбрасывается ещё на этапе сканирования каналов
        "skip_regex": _DATA_ENG_SKIP_RE + r"|"
                      r"ml[\s-]*engineer|machine learning engineer|mlops|ml.?инженер|analytics[\s-]*engineer|"
                      r"bi[\s-]*(?:developer|разработчик)|data (?:lead|manager|platform)|head of data|data team lead",
        "skip_companies": ["plata", "medvidi"],   # прошлые работодатели: не откликаемся
        "require_remote": False,
        # пост попадает в таблицу, только если роль из этого списка есть в заголовке или тексте
        "relevance_regex": r"data (?:analyst|scientist|science)|bi analyst|business intelligence analyst|product analyst|"
                           r"growth analyst|marketing analyst|quantitative analyst|research analyst|reporting analyst|"
                           r"аналитик данных|дата.?аналитик|data.?аналитик|продуктов\w+ аналитик|маркетинг\w* аналитик|"
                           r"аналитик bi|bi.?аналитик|исследователь данных|специалист по данным|дата.?сайентист|data.?сайентист",
        # find_channels.py: запросы глобального поиска и регулярка «нужная вакансия» для оценки канала
        "channel_queries": [
            "data analyst вакансии", "вакансии аналитик данных", "аналитик вакансии", "data science jobs", "data scientist jobs",
            "data jobs", "вакансии data", "ds вакансии", "аналитика вакансии", "продуктовый аналитик вакансии", "bi вакансии",
            "sql вакансии", "python вакансии", "вакансии it удаленно", "it вакансии", "remote jobs", "remote it jobs",
            "работа аналитик", "работа it", "вакансии стартап", "вакансии релокация", "jobs relocation", "analytics jobs",
            "ds jobs", "data careers", "вакансии финтех", "вакансии продукт", "it jobs", "data analytics", "аналитик данных",
            "data analyst", "data scientist", "data science", "вакансии удаленка", "удаленная работа it", "работа удаленно",
            "jobs ukraine it", "jobs kazakhstan it", "вакансии казахстан it", "вакансии беларусь it", "it jobs europe",
            "jobs cyprus it", "вакансии кипр", "вакансии грузия it", "вакансии армения it", "вакансии сербия",
            "вакансии gamedev", "вакансии igaming", "вакансии crypto", "web3 jobs", "вакансии маркетинг аналитик",
            "junior data", "junior аналитик", "job board", "карьера data",
        ],
        "channel_role_regex": r"data (?:analyst|scientist|science)|bi analyst|business intelligence analyst|product analyst|growth analyst|"
                              r"marketing analyst|quantitative analyst|research analyst|reporting analyst|аналитик данных|дата.?аналитик|"
                              r"data.?аналитик|продуктов\w+ аналитик|маркетинг\w* аналитик|аналитик bi|bi.?аналитик|исследователь данных|"
                              r"дата.?сайентист|data.?сайентист|\baналитик\b|\banalyst\b",
        "max_age_days": 30,
        "require_cv": True,
        "scan_session": _s("job_parser_session"),
        "send_session": _s("job_parser_session"),
        "send_xlsx_to_saved": True,       # после скана отправить xlsx в «Избранное» аккаунта scan_session
        "use_claude": True,               # Claude пишет письмо, если ключ рабочий; иначе hooks.py
        "template": None,                 # None → hooks.py
        "delay": 7,
        "email_enabled": True,
        "resend_after_days": 30,          # повторный отклик тому же человеку не раньше, чем через N дней
        "clear_chat_before_send": True,   # перед откликом удалять старую переписку (только у себя, только если нет входящих)
        "max_post_age_days": 3,           # responder: писать только по постам не старше N дней (--max-age-days N)
        "skip_rf_office": True,           # responder: пропускать «только РФ / гражданство РФ / офис без удалёнки» (--include-rf)
        "office_ok_geo": True,            # офис/гибрид в ЕС, на Кипре, в Грузии, Сербии не отсекать, а помечать (hooks.OFFICE_OK_GEO_RE)
        "name": "David",
        "name_en": "David",
        "gender": "m",
    },

    # ── AI / LLM / ML Engineer, AI Product Manager ───────────────────
    "ai": {
        **_files("ai_engineer", "cv.pdf"),
        "label": "AI Engineer",
        "hooks": "ai",
        "keywords": [
            "ai engineer", "ai-engineer", "llm", "genai", "gen ai", "generative", "ml engineer", "machine learning",
            "nlp", "rag", "prompt", "agent", "агент", "ai developer", "ai разработчик", "ai-разработчик",
            "ml-инженер", "ml инженер", "ai инженер", "ai-инженер", "ии-инженер", "инженер ии", "машинного обучения",
            "нейросет", "искусственн", "deep learning", "computer vision", "ai product", "ai manager",
            "вакансия", "ищем", "hiring", "we are looking",
        ],
        "target_roles": [
            # инженерные AI-роли
            "ai engineer", "ai-engineer", "ai/ml engineer", "ml/ai engineer", "llm engineer", "genai engineer",
            "generative ai", "gen ai engineer", "ml engineer", "machine learning engineer", "nlp engineer",
            "ai developer", "llm developer", "applied ai", "applied scientist", "ai researcher", "ai research engineer",
            "research engineer", "prompt engineer", "ai solutions engineer", "ai automation", "forward deployed engineer",
            "deep learning engineer", "computer vision engineer", "ai architect", "mlops engineer",
            # DS-роли с явным LLM/GenAI-уклоном: сюда лучше идёт AI-CV, чем аналитическое
            "genai", "gen ai", "generative ai", "llm", "agentic", "applied ml",
            "ai-инженер", "ai инженер", "ии-инженер", "ии инженер", "инженер ии", "инженер искусственного интеллекта",
            "ml-инженер", "ml инженер", "инженер машинного обучения", "инженер по машинному обучению",
            "llm-инженер", "llm инженер", "nlp-инженер", "nlp инженер", "ai-разработчик", "ai разработчик",
            "ml-разработчик", "ml разработчик", "разработчик ии", "разработчик llm", "разработчик нейросет",
            "специалист по машинному обучению", "специалист по ии", "промпт-инженер", "промпт инженер",
            # управленческие AI-роли (AI manager)
            "ai product manager", "ai project manager", "ai manager", "ai product owner", "ai продакт",
            "ai-продакт", "менеджер ai", "менеджер ии", "менеджер по ии", "руководитель ai-проект", "product manager ai",
            "product manager (ai", "product manager, ai", "ai pm",
        ],
        "skip_roles": [
            *_DATA_ENG_SKIP_ROLES,
            # не-инженерные «AI»-вакансии: разметка, контент, продажи, обучение
            "разметк", "annotat", "labeling", "labelling", "ai trainer", "тренер ии", "ai tutor", "копирайт", "copywrit",
            "контент", "content", "smm", "маркетолог", "marketing manager", "sales", "продаж", "sdr", "bdm",
            "дизайнер", "designer", "видео", "video", "3d", "unity", "unreal", "game designer", "гейм-дизайнер",
            "qa engineer", "тестировщик", "support", "поддержк", "преподават", "teacher", "tutor", "ментор", "куратор",
            # руководящие и стажёрские
            "head of", "director", "директор", "cto", "chief", "team lead", "teamlead", "тимлид", "руководитель отдела",
            "intern", "стажер", "стажёр", "junior",
        ],
        "skip_regex": _DATA_ENG_SKIP_RE + r"|"
                      r"разметк|annotat|label(?:l)?ing|ai[\s-]*(?:trainer|tutor)|тренер\w* ии|копирайт|copywrit|контент|content|\bsmm\b|"
                      r"маркетолог|marketing manager|\bsales\b|продаж|\bsdr\b|\bbdm\b|дизайнер|designer|видео|\bvideo\b|\b3d\b|unity|unreal|"
                      r"qa[\s-]*engineer|тестировщик|support|поддержк|преподава|teacher|tutor|ментор|куратор|"
                      r"head of|director|директор|\bcto\b|chief|team[\s-]*lead|тимлид|руководител\w* отдел|"
                      r"\bintern|стаж[её]р|junior",
        "skip_companies": ["plata", "medvidi"],
        "strict_skip": True,              # responder/watch: skip_regex режет заголовок даже при наличии целевой роли
        "title_roles_exclude": ["genai", "gen ai", "generative ai", "llm", "agentic", "applied ml"],   # не для поиска строки-заголовка
        "require_remote": False,
        "relevance_regex": r"ai[\s/-]*(?:ml[\s/-]*)?engineer|ml[\s/-]*(?:ai[\s/-]*)?engineer|machine learning engineer|llm[\s-]*(?:engineer|developer)|"
                           r"gen(?:erative)?[\s-]*ai|genai|nlp[\s-]*engineer|ai[\s-]*developer|applied (?:ai|scientist)|ai[\s-]*research\w*|"
                           r"research engineer|prompt[\s-]*engineer|ai[\s-]*solutions? engineer|ai[\s-]*automation|forward deployed|"
                           r"deep learning engineer|computer vision engineer|ai[\s-]*architect|mlops engineer|"
                           r"ai[\s-]*(?:product|project)?[\s-]*(?:manager|owner|продакт|менеджер)|product manager[^\n]{0,25}(?:\bai\b|\bии\b|llm|genai)|"
                           r"(?:ai|ии)[\s-]*инженер|инженер\w* (?:ии|искусственного интеллекта|машинного обучения|по машинному обучению)|"
                           r"ml[\s-]*инженер|llm[\s-]*инженер|nlp[\s-]*инженер|(?:ai|ml|llm|ии)[\s-]*разработчик|"
                           r"разработчик\w* (?:ии|ml|llm|нейросет)|специалист\w* по (?:машинному обучению|ии)|промпт[\s-]*инженер|"
                           r"менеджер\w* (?:ai|ии)|руководител\w* ai[\s-]*проект",
        "channel_queries": [
            "ai jobs", "ai engineer jobs", "llm jobs", "ml jobs", "machine learning jobs", "ml engineer вакансии", "ai вакансии",
            "вакансии ai", "вакансии ml", "вакансии llm", "nlp вакансии", "ai careers", "genai jobs", "ai hiring", "вакансии нейросети",
            "вакансии ии", "ии вакансии", "работа ai", "работа ml", "deep learning jobs", "mlops jobs", "data science ml jobs",
            "ai remote jobs", "remote ml jobs", "ai talent", "llm engineer", "ai engineer", "вакансии data science ml",
            "ml вакансии удаленно", "ai product manager jobs", "remote jobs", "it jobs europe", "вакансии релокация",
            # удалёнка и Европа/Кипр/Грузия/Сербия (добавлено 2026-11-24)
            "remote europe jobs", "eu remote jobs", "вакансии европа it", "вакансии удаленка python", "remote python jobs",
            "work from anywhere jobs", "cyprus it jobs", "вакансии кипр", "serbia it jobs", "вакансии сербия", "georgia it jobs",
            "вакансии грузия it", "relocation it jobs", "jobs for expats it", "вакансии за рубежом it",
        ],
        "channel_role_regex": r"\bai[- ]?engineer|llm[- ]?engineer|genai|generative ai|applied ai|ai[- ]?developer|ai automation|"
                              r"ai[- ]?разработчик|ai[- ]?инженер|\bllm\b|\bml[- ]?engineer|machine learning engineer|ml[- ]?инженер|"
                              r"mlops|\bnlp\b|prompt engineer|agent engineer|ии[- ]?инженер|ai[- ]?agent|ai product manager",
        "max_age_days": 30,
        "require_cv": True,
        "scan_session": _s("job_parser_session"),
        "send_session": _s("job_parser_session"),
        "send_xlsx_to_saved": True,
        "use_claude": False,              # короткий универсальный шаблон, Claude/крючки не используются
        "template": os.path.join(PROFILES_DIR, "ai_engineer", "message_template.txt"),
        "delay": 7,
        "email_enabled": True,
        "resend_after_days": 30,
        "clear_chat_before_send": True,
        "max_post_age_days": 3,
        "skip_rf_office": True,
        "office_ok_geo": True,
        "name": "David",
        "name_en": "David",
        "gender": "m",
    },

    "dpm": {
        **_files("david_pm", "cv.pdf"),
        "label": "Product Manager (AI / Data)",
        "hooks": None,
        "keywords": [
            "product manager", "product owner", "product lead", "technical product manager", "ai product", "data product",
            "продакт", "продукт", "менеджер продукта", "владелец продукта", "(m/w/d)", "вакансия", "ищем", "hiring", "we are looking",
        ],
        "target_roles": [                 # только продуктовые роли с AI/Data/Technical/Growth/Platform-уклоном — остальное режет skip_regex
            "product manager", "product owner", "product lead", "technical product manager", "ai product manager", "data product manager",
            "продакт", "продакт-менеджер", "продукт-менеджер", "менеджер продукта", "владелец продукта", "produktmanager",
        ],
        "skip_roles": [
            "intern", "стажер", "junior", "trainee", "project manager", "проджект", "руководитель проект", "delivery manager", "scrum master",
            "product designer", "product analyst", "product marketing", "marketing", "sales", "director", "cpo", "chief", "vp ",
            "casino", "казино", "igaming", "betting", "sportsbook", "crypto", "крипт", "web3", "payments", "платеж", "psp",
            "designer", "дизайнер", "developer", "разработчик", "engineer", "инженер", "analyst", "аналитик",
        ],
        "skip_regex": r"\bintern|стаж[её]р|junior|trainee|project[\s-]*manager|проджект|руководител\w* проект|delivery|scrum|"
                      r"product (?:designer|analyst|marketing)|дизайнер|designer|аналитик|analyst|marketing|маркетинг|\bsales\b|продаж|"
                      r"director|директор|\bcpo\b|chief|\bvp\b|casino|казино|igaming|betting|sportsbook|crypto|крипт|web3|payments?\b|платеж|\bpsp\b|"
                      r"developer|разработчик|engineer|инженер",
        "skip_companies": ["plata", "medvidi", "amex"],
        "strict_skip": True,
        "relevance_regex": r"product[\s-]*(?:owner|manager|lead)|продакт|продукт[\s-]*менеджер|менеджер\w* (?:по )?продукт|владел\w* продукт|produkt[\s-]*(?:manager|owner)",
        "channel_queries": [],
        "channel_role_regex": r"product[\s-]*(?:owner|manager)|продакт",
        "require_cv": True,
        "scan_session": _s("job_parser_session"),
        "send_session": _s("job_parser_session"),
        "send_xlsx_to_saved": False,
        "use_claude": False,
        "template": os.path.join(PROFILES_DIR, "david_pm", "message_template.txt"),
        "delay": 8,
        "email_enabled": True,
        "resend_after_days": 30,
        "clear_chat_before_send": False,
        "max_post_age_days": 3,
        "skip_rf_office": True,
        "office_ok_geo": True,
        "name": "David",
        "name_en": "David",
        "gender": "m",
    },
}
PROFILE_ALIASES = {"default": "pa", "product_analyst": "pa", "ai_engineer": "ai", "david_pm": "dpm", "pm": "dpm"}


def get_profile(argv: list[str] | None = None) -> dict:
    """--profile <name> из argv или переменная VAC_PROFILE; по умолчанию pa."""
    import sys
    argv = argv if argv is not None else sys.argv
    name = os.getenv("VAC_PROFILE", "pa")
    if "--profile" in argv:
        name = argv[argv.index("--profile") + 1]
    name = PROFILE_ALIASES.get(name, name)
    if name not in PROFILES:
        raise SystemExit(f"Неизвестный профиль '{name}'. Доступные: {', '.join(PROFILES)}")
    prof = dict(PROFILES[name])
    prof["name_key"] = name
    return prof
