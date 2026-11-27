# vac-bot

Job-search automation I run every day. It watches Telegram job channels, pushes the vacancies that fit me to a Telegram bot where I approve each reply with one tap, fills application forms on company sites with a browser agent, and reconciles everything against my mailbox so nothing is sent twice.

No LLM in the hot path: the scanner, the matcher and the form filler are deterministic and cheap to run. An LLM is optional for drafting cover letters.

```
Telegram channels ──> vac_bot.py / watch.py ──> profile table (xlsx)
                                   │
                                   ├─> Telegram bot card: "Send" / "Skip" / "Fill form"
                                   │       └─> responder.py: Telegram DM or email with the CV attached
                                   └─> apply_web.py: Playwright agent fills the ATS form (Greenhouse, Lever,
                                        Ashby, Workable, Comeet, Pinpoint, custom sites)
mailbox (IMAP) ──> mail_tracker.py ──> status per application, "already applied" guard
```

## What is in here

| File | Role |
|---|---|
| `vac_bot.py` | Scans 200+ channels with Telethon, pre-filters by role regex, extracts title, company, salary, contact (Telegram handle or email) and the post link, dedupes into the profile's `vacancies.xlsx`. Handles channel footers, reposts, `#CV` resume posts, screenshot-only channels (OCR via Apple Vision). |
| `watch.py` | Long-running watcher: polls channels every few minutes, sends "hot" vacancies as cards to a Telegram bot with inline buttons, keeps a persistent pending queue, retries failed sends, supports `/digest`, `/test`. |
| `responder.py` | Sends the reply: Telegram message with PDF, or email via SMTP; respects a 30-day "already messaged" rule per contact, flood-wait and spam limits. |
| `hooks.py` | Builds a short personalised message from resume facts matched to the vacancy text (keyword "hooks"), plus office/remote and country filters. |
| `apply_web.py` | Playwright form filler. Maps form labels to applicant data from `applicant.yaml`, uploads the CV, answers yes/no and custom questions, submits and verifies the confirmation. See guardrails below. |
| `apply_batch.py` | Batch runner over ATS links. |
| `export_applications.py` | "Where to apply" table per profile: unapplied vacancies with contacts and links, salary parsed to €/month. |
| `mail_tracker.py` | Read-only IMAP tracker: which applications got replies, rejections, interviews. |
| `find_channels.py` | Finds new job channels and scores them by how often posts contain a direct contact. |
| `profiles.py` | One profile per target role (AI engineer, data/product analyst, AI product manager): channels, keywords, skip rules, templates, which account sends. |

## Guardrails in the form agent

Web pages are untrusted input. `apply_web.py` therefore:

- reads the page state first and stops with a distinct exit code when the job is closed, an application already exists, the site enforces an application limit, a login is required, a bot check or an email verification code appears;
- never types into password, one-time code, card, passport, IBAN or date-of-birth fields, and skips honeypot fields;
- takes values only from `applicant.yaml` and explicit `--answer` flags, strips control characters and caps lengths; an answer whose regex matches too many fields is rejected instead of being sprayed across the form;
- uploads the CV only into document inputs, never into photo inputs;
- refuses to continue if a redirect leaves the original domain or a known ATS domain; dismisses dialogs and closes popups; enforces a time budget per form;
- counts a submission as successful only if the confirmation text appears after the click and was not on the page before, and treats validation errors as failure;
- logs every attempt to `apply_results.jsonl` and refuses to resubmit to a URL that already succeeded unless `--again` is passed.

Everything sent from the Telegram side goes through the bot card first, so a human approves each message.

## Running it

```bash
pip install -r requirements.txt && playwright install chromium
cp .env.example .env                       # Telegram API id/hash, mailbox app password, bot token
cp profiles/ai_engineer/applicant.example.yaml profiles/ai_engineer/applicant.yaml
python vac_bot.py --profile ai             # one scan
python watch.py --profile ai --approve     # watcher + bot
DRY_RUN=false python responder.py --profile ai
python apply_web.py <job url> --profile ai --submit --title "..." --company "..."
python export_applications.py --profile ai
python mail_tracker.py --since 2026-11-01
```

Each profile lives in `profiles/<dir>/` with its channel list, message template, CV (git-ignored) and tables. Telegram sessions, `.env`, CVs, applicant data and application logs are git-ignored.

Detailed Russian documentation: [docs/README.ru.md](docs/README.ru.md).

## Status

Personal tool, actively used since autumn 2026: about 1 400 vacancies collected in the analyst profile alone and roughly 300 applications sent across profiles. Telegram replies go out only after I approve the card; web-form batches run under the guardrails above and are reviewed from the results log.
