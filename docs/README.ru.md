# vac_bot — поиск вакансий в Telegram и автоматические отклики

Сканирует Telegram-каналы с вакансиями, складывает подходящие посты в таблицу профиля и
отправляет отклики (Telegram или email) с PDF-резюме. Три независимых профиля, каждый в своей папке:

| Профиль | Папка | Кто и что ищем | Отклики от аккаунта |
|---|---|---|---|
| `pa` | `profiles/product_analyst/` | David · Product / Data Analyst, Data Scientist, BI | `sessions/job_parser_session` |
| `ai` | `profiles/ai_engineer/` | David · AI / LLM / ML Engineer, AI Product Manager | `sessions/job_parser_session` |

Профиль задаётся флагом `--profile pa|ai|hr` (или переменной `VAC_PROFILE`). Без флага — `pa`.

---

## 1. Установка и настройка

Все скрипты запускаются из корня проекта интерпретатором `python` из miniconda (не `python3`):

```bash
cd ~/Downloads/vac_bot
pip install -r requirements.txt          # один раз
cp .env.example .env                     # и заполнить
```

### `.env`

| Переменная | Что это |
|---|---|
| `TG_API_ID`, `TG_API_HASH` | Telegram API (my.telegram.org), общие для всех аккаунтов |
| `EMAIL_FROM`, `EMAIL_PASSWORD` | Gmail и App Password: email-отклики и `mail_tracker.py` |
| `DRY_RUN` | `true` = только предпросмотр, ничего не отправляется; `false` = реальная отправка |
| `ANTHROPIC_API_KEY` | необязательно: если ключ рабочий, `responder.py` пишет текст через Claude, иначе `hooks.py` |

Значение из командной строки имеет приоритет над `.env`: `DRY_RUN=false python responder.py --profile ai`.

### Telegram-сессии (`sessions/`)

| Файл | Чей аккаунт | Для чего |
|---|---|---|
| `job_parser_session` | David | чтение каналов для всех профилей, отклики `pa` и `ai` |
| `watch_session` | любой | наблюдатель `watch.py` (создаётся при первом запуске) |

Первый запуск с новой сессией спросит телефон и код из Telegram. Два процесса не должны одновременно
использовать один файл сессии. Сессии и `.env` в git не попадают (`.gitignore`).

---

## 2. Структура проекта

```
vac_bot/
├── vac_bot.py          сканер каналов → profiles/<dir>/vacancies.xlsx
├── responder.py        отклики по таблице профиля (TG с PDF или email)
├── watch.py            наблюдатель: новые посты в реальном времени → карточка в «Избранное», отправка по «+»
├── hooks.py            текст отклика для pa: «крючки» по тексту вакансии (набор ai оставлен про запас), фильтр РФ/офис
├── profiles.py         настройки профилей: роли, регулярки, пути, сессии
├── find_channels.py    поиск и оценка новых каналов для профиля
├── ocr.py              OCR скриншотов (Apple Vision, macOS) для каналов с пометкой `ocr`
├── mail_tracker.py     статусы откликов из Gmail → applications_mail.xlsx
├── requirements.txt, .env.example, .gitignore
├── sessions/           *.session (не в git)
└── profiles/
    ├── product_analyst/
    ├── ai_engineer/
    └── hr_recruiting/
```

Содержимое папки профиля:

| Файл | Назначение | В git |
|---|---|---|
| `channels.txt` | список каналов, строки с `#` — комментарии; слово `ocr` в комментарии включает OCR скриншотов | да |
| `channels_core.txt` | каналы с лучшей историей ответов, на них подписывает `watch.py --join-core` (pa) | да |
| `message_template.txt` | шаблон отклика с автоподстановкой (ai, hr) | да |
| `vacancies.xlsx` | таблица вакансий и отметки откликов (`applied_at`, `contact_used`, `notes`) | нет |
| `web_vacancies.xlsx` | вакансии с сайтов и ручного поиска: ссылка на подачу, контакты, статус отклика | нет |
| `resume.txt` | текст резюме: факты для текста отклика и для Claude | нет |
| `*.pdf` | CV, прикладывается к каждому отклику (`require_cv`) | нет |
| `state.json`, `watch_state.json`, `watch_entities.json` | последний прочитанный пост по каналам; кэш резолвов наблюдателя | нет |
| `channel_scores.json`, `channel_candidates.json` | кэш `find_channels.py` | нет |

Данные профилей (таблицы, резюме, состояние) исключены из git как персональные. Для приватного
репозитория можно убрать соответствующий блок в `.gitignore`.

---

## 3. Профили (`profiles.py`)

|---|---|---|---|
| Целевые роли | Data / Product / BI Analyst, Data Scientist | AI / LLM / ML / NLP Engineer, GenAI, Applied AI, Prompt Engineer, AI Product/Project Manager, DS с LLM/GenAI в названии | HR, рекрутер, ресёрчер, сорсер, HRBP |
| Исключено | Data/ML/Analytics Engineer, BI Developer, Data Lead, бизнес/системный аналитик | Data Engineer; разметка, AI-trainer, контент, продажи, дизайн, QA, support; head/director/CTO/team lead; intern/junior | head of, директор, продажи, product, аналитик… |
| Стоп-лист компаний | plata, medvidi | plata, medvidi | нет |
| Текст отклика | `hooks.py`, набор `pa` | `message_template.txt` (короткий универсальный) | `message_template.txt` |


| TG / email | оба | оба | только TG |
| Свежесть постов (responder) | ≤3 дней | ≤3 дней | без ограничения |
| Фильтр «только РФ / офис» | да | да | нет (свой `require_remote`) |
| Задержка между откликами | 7 с | 7 с | 5 с |

Как устроен отбор поста в сканере (одинаково для всех профилей):

1. `keywords` — грубый префильтр по подстрокам;
2. `relevance_regex` — роль профиля должна быть в заголовке или в тексте;
3. `skip_regex` — заголовок с исключённой ролью отбрасывается;
4. `require_remote` / `remote_regex` — только для `hr`.

В `responder.py` и `watch.py` дополнительно: `target_roles` / `skip_roles` по заголовку (для `ai` с `strict_skip`:
`skip_regex` режет заголовок даже при целевой роли), `skip_companies`, `skip_rf_office`, свежесть.

Профили `pa` и `ai` читают одни и те же каналы (в `ai` AI-каналы вынесены наверх списка) и пишут с одного
аккаунта. Один и тот же пост может попасть в обе таблицы; двойной отклик исключён: по Telegram `responder`
смотрит реальную переписку за 30 дней, по email — адреса, на которые уже писали из соседнего профиля.

Фильтров «вакансия / не вакансия» и дайджестов нет, Claude в сканере не вызывается (решение 2026-11-18):
реклама и подборки с упоминанием нужных ролей тоже попадают в таблицу — отсеивай глазами.

---

## 4. Сканер: `vac_bot.py`

```bash
python vac_bot.py --profile pa            # channels.txt профиля → vacancies.xlsx; state.json помнит прочитанное
python vac_bot.py --profile ai
python vac_bot.py --profile hr
python vac_bot.py --profile ai --rescan-days 7   # перечитать 7 дней, игнорируя state (дубли не добавляются)
python vac_bot.py --profile pa --ocr-all         # OCR скриншотов во всех каналах, а не только с пометкой ocr
```

Первый прогон профиля читает до 30 дней истории (`max_age_days`), дальше только новые посты, поэтому два
прогона подряд дают «Новых вакансий: 0» — это нормально. Каждая строка получает `run_id` (время прогона):
`responder.py` по умолчанию берёт только последний прогон. Для профилей Давида xlsx после прогона уходит в
«Избранное» Telegram (`send_xlsx_to_saved`).

**OCR.** Если в `channels.txt` у канала в комментарии стоит `ocr`, посты-картинки с короткой подписью
распознаются через Apple Vision (`ocr.py`, пакет `ocrmac`, офлайн). Распознанный текст ставится перед подписью
и отмечен строкой `— подпись к посту —`. На других ОС такие посты пропускаются.

---

## 5. Отклики: `responder.py`

```bash
python responder.py --profile ai                      # предпросмотр (DRY_RUN=true): кому, с каким CV, какой текст
DRY_RUN=false python responder.py --profile ai        # реальная отправка
DRY_RUN=false python responder.py --profile pa --since-hours 48   # строки прогонов за 48 часов
DRY_RUN=false python responder.py --profile pa --all              # все строки без отклика
DRY_RUN=false python responder.py --profile ai --max-age-days 7   # посты до 7 дней (0 — без ограничения)
DRY_RUN=false python responder.py --profile ai --include-rf       # писать и в «только РФ / офис»
DRY_RUN=false python responder.py --profile pa --tg-only          # без email
```

Что делает с каждой строкой без `applied_at`: проверяет роль, стоп-лист компаний, РФ/офис, свежесть; достаёт
контакт (`tg_contact` → @username из текста → email); для Telegram проверяет, что это человек, а не канал/бот,
что ему не писали за `resend_after_days` (30) и нет входящих; чистит у себя старую переписку
(`clear_chat_before_send`); отправляет PDF с подписью (или письмо с вложением); пишет `applied_at`,
`contact_used` в таблицу после каждого отклика. Без PDF отправка блокируется (`require_cv`).

Текст профиля `ai` — короткий универсальный шаблон `profiles/ai_engineer/message_template.txt`
(блоки `TG` / `EN` / `EMAIL` / `EMAIL_EN`, подстановка `{title}` и `{company_part}`):
«Привет! Отклик на вакансию: {title}. Прикрепляю CV.» Язык блока выбирается по вакансии.

Текст профиля `pa` собирает `hooks.py`: первая строка про вакансию, затем 1–2 «крючка» — предложения
с фактами и цифрами из резюме, которые совпали с текстом вакансии, затем строка про резюме. Набор `HOOKS_AI`
в `hooks.py` оставлен: чтобы вернуть крючки для `ai`, поставь в `profiles.py` `"template": None`. Локация не
упоминается. Предпросмотр крючков по таблице без отправки:

```bash
python hooks.py ai 10       # первые 10 строк profiles/ai_engineer/vacancies.xlsx
```

Фильтр «офис/гибрид без удалёнки» (`hooks.is_rf_or_office`) у профилей David гео-зависимый (`office_ok_geo`): офис или гибрид
в ЕС, Швейцарии, Норвегии, на Кипре, в Грузии и Сербии не отсекается, а помечается `🏢 офис/гибрид: <гео>` в выводе responder
и в карточке наблюдателя; остальной офис и «только РФ» по-прежнему пропускаются (`--include-rf` снимает оба фильтра).

Если Telegram вернул PEER_FLOOD («аккаунт ограничен»), скрипт останавливается, строки остаются без
`applied_at`; статус у @SpamBot, повторить через несколько часов. Остановить процесс: `Ctrl+C` или `pkill -f responder.py`.

---

## 6. Наблюдатель: `watch.py`

По свежим постам (до 3 дней) рекрутёры отвечают заметно чаще, поэтому есть режим реального времени:

```bash
python watch.py --profile ai                       # первый запуск спросит телефон и код: сессия sessions/watch_session
python watch.py --profile ai --approve             # ответ «+» на карточку в Избранном = отправить черновик с PDF
python watch.py --profile pa --join-core           # подписаться на каналы из channels_core.txt (мгновенные события)
python watch.py --profile ai --once --dry --session job_parser_session   # один проход, только печать
nohup python watch.py --profile ai --approve > watch_ai.log 2>&1 &      # в фоне; остановить: pkill -f watch.py
```

Подписанные каналы дают событие за секунды, остальные опрашиваются раз в `--poll` минут (по умолчанию 10).
Лимит Telegram на резолв `@username` (около 200 за несколько часов на аккаунт, дальше FloodWait на часы) обходится так:
при старте кэш каналов копируется из сессии `--warm-from` (по умолчанию `job_parser_session`, тот же аккаунт),
каналы без кэша резолвятся по одному с паузой и лимитом `--max-resolves` (120), а первый FloodWait останавливает
весь опрос до конца ожидания, не трогая события по подписанным каналам. Резолвы каналов с fragment-юзернеймами
хранятся в `profiles/<dir>/watch_entities.json`.
Пост разбирается как в `vac_bot.py` и дописывается в таблицу профиля. «Горячая» вакансия (роль профиля, есть
контакт, не РФ/офис) приходит карточкой с черновиком (шаблон профиля или `hooks.py`). Если в `.env` задан `WATCH_BOT_TOKEN` (бот от @BotFather, один раз нажми у него Start), карточка приходит от бота в личку со звуком и кнопками «Отправить» / «Пропустить»; бот слушается только владельца аккаунта наблюдателя, ожидающие карточки лежат в `watch_pending.json` и переживают перезапуск, `/status` показывает их число. Подходящие посты без контакта тоже приходят карточкой «📎» со ссылкой на отклик и кнопкой «Откликнулся», которая ставит `applied_at` в таблице (отключить: `--no-link-cards`); `/digest [часов]` присылает карточки по всем подходящим постам за N часов без отклика. Без токена карточка уходит в «Избранное» (без уведомления, так устроен Telegram) и отправка идёт ответом «+».
Без `--approve` наблюдатель никому не пишет. Таблицу `watch.py` и `responder.py` делят через lock-файлы,
запускать можно одновременно. Для `pa` и `ai` нужны разные сессии наблюдателя или запуск по очереди.

---

## 7. Поиск каналов: `find_channels.py`

```bash
python find_channels.py --profile ai --target 250
python find_channels.py --profile pa --skip-search --skip-mentions   # только проверить накопленных кандидатов
python find_channels.py --profile pa --rescore               # перепроверить все известные каналы
python find_channels.py --profile ai --max-resolves 100      # лимит резолвов имён за запуск (FloodWait)
```

Кандидаты: глобальный поиск Telegram по `channel_queries` профиля и упоминания @каналов в постах известных
каналов. Оценка: живой (пост ≤14 дней), ≥300 подписчиков, доля вакансий среди 40 последних постов, число
вакансий нужной роли (`channel_role_regex`). Уже подключённые каналы не удаляются, ручные комментарии и пометка
`ocr` сохраняются. Telegram ограничивает резолв имён (~200 за несколько часов): при FloodWait скрипт
останавливается с сохранением прогресса.

---

## 7a. apply_web.py — автозаполнение форм на сайтах (без LLM)

Для карточек «📎» со ссылкой на сайт. Данные берутся из `profiles/<dir>/applicant.yaml` (в git не попадает; поля `???`
заполни сам), резюме — из профиля. Нужны `playwright` и браузер: `pip install playwright pyyaml && python -m playwright install chromium`.

```bash
python apply_web.py URL --profile ai --headed          # открыть окно с заполненной формой, проверить и нажать Submit самому
python apply_web.py URL --profile ai                   # headless: заполнить, скриншот в profiles/<dir>/apply_screens/, не отправлять
python apply_web.py URL --profile ai --submit          # нажать Submit, если нет пустых обязательных полей и капчи
python apply_web.py URL --profile ai --title "AI Engineer" --company Acme   # для текста cover letter
```

Что умеет: найти форму (при необходимости нажать Apply), заполнить имя, email, телефон, страну, компанию, должность,
LinkedIn/GitHub, cover letter из yaml, поставить галочки согласия, ответить на вопросы «нужна ли виза / есть ли право на
работу / работали ли у нас» значениями из yaml, приложить PDF во все поля резюме. Что не умеет: капчи (Lever, часть
Greenhouse), вопросы про опыт («есть ли опыт с X?»), Workday / SuccessFactors / iCIMS с регистрацией, LinkedIn.
В карточке бота кнопка «📝 Заполнить форму» запускает `--headed` на этом Mac: окно с заполненной формой, Submit нажимаешь сам,
потом «Откликнулся». Лог запусков: `apply_web.log`.

## 7b. export_applications.py — таблица «куда откликаться»

```bash
python export_applications.py --profile ai            # profiles/ai_engineer/applications_ai.xlsx, 14 дней
python export_applications.py --profile po --min-eur 5000 --days 30
```

Целевые роли без отклика (applied_at пусто, контакт не использован ни в одном профиле Давида), без резюме соискателей и «только РФ»,
с контактом или ссылкой на отклик; колонки: дата, вакансия, компания, формат/гео, контакт, ссылка, пост, канал, зп, статус.
`--min-eur N` отбрасывает вакансии с явно низкой зарплатой (годовые суммы делятся на 12, инвестиции «$980M» и ставки «за час» не считаются).

## 8. Почта: `mail_tracker.py`

```bash
python mail_tracker.py                    # последние 30 дней → applications_mail.xlsx
python mail_tracker.py --since 2026-09-01
```

Читает Gmail по IMAP (только чтение) и собирает отклики, подтверждения, отказы, приглашения. Листы
**Applications**, **Action needed**, **Active**, **Threads**; статусы `applied`, `received`, `apply_via_portal`
(просят подать через портал, ссылка в `portal_link`), `consent_needed`, `interview`, `offer`, `rejected`, `update`.
Один файл на оба профиля Давида, в git не попадает.

---

## 9. Типовые сценарии

```bash
# AI Engineer: собрать свежие посты и откликнуться
python vac_bot.py --profile ai
python responder.py --profile ai                   # посмотреть
DRY_RUN=false python responder.py --profile ai     # отправить

# Product / Data Analyst
python vac_bot.py --profile pa
DRY_RUN=false python responder.py --profile pa

python vac_bot.py --profile hr
DRY_RUN=false python responder.py --profile hr

# Статусы по почте
python mail_tracker.py
```

Вакансии с сайтов (ATS-формы, hh.ru, карьерные страницы) ведутся вручную в `profiles/<dir>/web_vacancies.xlsx`:
колонки «прямая_ссылка», «ссылка_на_подачу», «telegram», «email», «отклик_был». Серые строки — отклик уже есть
или вакансия закрыта.

---

## 10. Git

```bash
cd ~/Downloads/vac_bot
git init
git add .
git status                     # убедиться, что .env, sessions/, *.xlsx, *.pdf, resume.txt не попали
git commit -m "vac_bot: профили pa / ai / hr, общий код"
git remote add origin <url>
git push -u origin main
```

В репозиторий попадает код, `channels.txt` профилей, шаблон HR и `.env.example`. На новой машине: клонировать,
`pip install -r requirements.txt`, заполнить `.env`, положить CV и `resume.txt` в папки профилей, при первом
запуске авторизовать сессии.

---

## 11. Известные ограничения

- Data Engineer / Data Architect / ETL / DWH исключены из обоих профилей Давида (`skip_regex`).
- Telegram может ограничить аккаунт за сообщения не-контактам (PEER_FLOOD): отклики по Telegram встают до снятия
  лимита, email работает.
- Telegram даёт FloodWait на массовый резолв имён каналов; чтение уже известных каналов при этом работает.
- OCR скриншотов работает только на macOS.
- Инструменты для Австрии (karriere.at, austria_apply), Glassdoor, CorgiWork и дайджест дизайна вынесены из
  проекта 2026-11-23 в `~/Downloads/vac_bot_archive_2026-11-23/`.