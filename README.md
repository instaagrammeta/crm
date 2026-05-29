# Animated Userbot SaaS Platform

A multi-tenant platform that lets anyone activate a personal Telegram userbot
that turns their outgoing messages into animated, fancy-font text — without
ever leaving Telegram.

Each user opens a Telegram Mini App, signs in with their phone number, and the
platform spins up a dedicated `Telethon` worker for them. From the Mini App
they can pick fonts, animation styles, speed, and pause/resume the bot.
An admin panel lets the operator manage the shared pool of `api_id` /
`api_hash` credentials, monitor sessions, and kill them when needed.

## Architecture

```
   Telegram user ── /start ──▶  aiogram Bot  ──▶  WebApp button
                                                     │
                                                     ▼
                                          ┌─ Telegram Mini App ─┐
                                          │  Vue 3 SPA           │
                                          │  (login + settings)  │
                                          └──────────┬───────────┘
                                                     │ HTTPS
                                                     ▼
                                          ┌─ Flask backend ──────┐
                                          │  /api/miniapp/*      │
                                          │  /api/admin/*        │
                                          │  Userbot Manager     │
                                          │  Watchdog            │
                                          └──────────┬───────────┘
                                                     │
                                                     ▼
                                                Telegram MTProto
```

* **Backend** — `Flask` + `Telethon` + `aiogram`, single Python process.
* **Database** — SQLite (zero-ops, fits on a single VPS).
* **Frontend** — Vue 3 (loaded from CDN, no build step required), Mini App
  themed with the official Telegram WebApp colour palette, plus a Donezo-style
  admin panel.
* **i18n** — Tajik, Russian, English.
* **Theme** — light/dark, follows `Telegram.WebApp.colorScheme` automatically.

## Bug fixes vs. the original `main.py`

The original animation broke two things on every `edit()`:

1. **Premium emojis** got downgraded to plain ones because
   `MessageEntityCustomEmoji` was not re-attached.
2. **Links** stopped being clickable because Telegram only auto-links URLs on
   the first send, not on subsequent edits.

Both are fixed in `app/userbot/template.py`:

* The original entities (`MessageEntityCustomEmoji`, `MessageEntityUrl`,
  `MessageEntityTextUrl`) are extracted from `event.message`.
* During every `event.edit()` the entities are re-computed for the current
  partial text and passed via `formatting_entities=`.
* URL spans and custom-emoji spans are skipped by the per-character animator —
  they are written out as a single chunk so the entity offsets stay correct.

## Project layout

```
project/
├── requirements.txt
├── .env.example
├── README.md
├── run.py                        # entrypoint: Flask + aiogram + manager
└── app/
    ├── server.py                 # Flask factory
    ├── config.py
    ├── db.py                     # SQLite schema + queries
    │
    ├── auth/
    │   ├── tma.py                # Telegram Mini App initData HMAC check
    │   └── admin.py              # admin password + JWT
    │
    ├── tg_bot/
    │   ├── bot.py                # aiogram bot (the public bot)
    │   ├── handlers.py
    │   └── keyboards.py
    │
    ├── userbot/
    │   ├── template.py           # the userbot logic (with bug fixes)
    │   ├── login_flow.py         # phone → code → 2FA orchestrator
    │   ├── worker.py             # one Telethon client = one user
    │   ├── manager.py            # process pool
    │   └── watchdog.py           # detects logged-out sessions
    │
    ├── api/
    │   ├── miniapp.py            # /api/miniapp/*
    │   └── admin.py              # /api/admin/*
    │
    ├── i18n/
    │   ├── tj.json
    │   ├── ru.json
    │   └── en.json
    │
    ├── templates/
    │   ├── miniapp.html
    │   └── admin/
    │       ├── login.html
    │       └── index.html
    │
    └── static/
        ├── miniapp.js
        ├── miniapp.css
        ├── admin.js
        └── admin.css
```

## Quickstart

```bash
git clone https://github.com/instaagrammeta/crm.git
cd crm
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env
# generate the admin password hash:
python -c "import bcrypt;print(bcrypt.hashpw(b'YOUR_PASSWORD', bcrypt.gensalt()).decode())"
# paste the result into ADMIN_PASSWORD_HASH

python run.py
```

Then in [@BotFather](https://t.me/BotFather):

1. `/setdomain` → your `PUBLIC_BASE_URL` host.
2. `/newapp` (or `/myapps`) → set the Mini App URL to
   `${PUBLIC_BASE_URL}/miniapp`.

## Admin workflow

1. Browse to `${PUBLIC_BASE_URL}/admin`, sign in with the admin credentials.
2. **API Hash Pool** → add one or more `(api_id, api_hash)` pairs (each
   gets reused for up to `MAX_USERS_PER_API_HASH` users — default 15).
3. **Users** tab — see every signed-in user, their session state, message
   stats, and a “kill session” button.

End users never have to copy `api_id` / `api_hash` themselves — the platform
hands one out from the pool when they log in.
