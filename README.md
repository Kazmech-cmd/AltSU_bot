# AltSU Bot

**English** | [Русский](README.ru.md)

Telegram bot and Mini App for the Altai State University student portal (`lk.asu.ru`).

## Features

- **Timetable** — current and next week schedule (`/timetable`, Mini App)
- **Study Plan** — subjects, hours, grades, and course switching (`/plan`, `/plan 1..N`)
- **Messages** — view inbox, read, and send messages (`/messages`, Mini App)
- **Certificates & Orders** — request, cancel, download certificates, and view orders (Mini App)
- **AI Assistant** — answer questions about your schedule (`/ask ...` or `Бот: ...`)

## Tech Stack

- Python 3.12, `aiogram` 3, `FastAPI`, `uvicorn`
- `httpx`, `BeautifulSoup4`, `lxml`, `selenium` (optional browser fallback)
- `openai` SDK (Google Gemini, OpenAI, or compatible endpoints)
- `cryptography` (Fernet) + optional Upstash Redis session storage

## Quick Start

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# Linux/macOS: source venv/bin/activate

pip install -r requirements.txt
```

Create a `.env` file with at least `BOT_TOKEN` and run:

```bash
python -m altgu_bot
```

### Environment Variables

| Variable | Required | Default | Description |
|---|---|---|---|
| `BOT_TOKEN` | Yes | — | Telegram bot token |
| `GEMINI_API_KEY` | No | — | Google Gemini API key for AI assistant |
| `OPENAI_API_KEY` | No | — | OpenAI (or compatible) API key |
| `UPSTASH_REDIS_REST_URL` | No | — | Upstash Redis REST URL for sessions |
| `UPSTASH_REDIS_REST_TOKEN` | No | — | Upstash Redis REST token |
| `PORTAL_URL` | No | `https://lk.asu.ru` | Portal base URL |
| `FETCH_MODE` | No | `auto` | `auto`, `http`, or `selenium` |
| `TIMEZONE` | No | `Asia/Barnaul` | Timezone for AI & study plan |
| `WEBAPP_PORT` | No | `8000` | FastAPI / Mini App port |

## Docker

```bash
# HTTP mode (lightweight)
docker build -t altgu-bot .
docker run --env-file .env -p 8000:8000 altgu-bot

# With Chromium + Selenium
docker build -f Dockerfile.selenium -t altgu-bot-selenium .
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```
