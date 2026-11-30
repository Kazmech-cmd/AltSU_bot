# AltSU Bot

[English](README.md) | **Русский**

Telegram-бот и Mini App для личного кабинета студента АлтГУ (`lk.asu.ru`).

## Возможности

- **Расписание** — на текущую и следующую неделю (`/timetable`, Mini App)
- **Учебный план** — дисциплины, часы, оценки и переключение курсов (`/plan`, `/plan 1..N`)
- **Почта** — просмотр, чтение и отправка сообщений (`/messages`, Mini App)
- **Справки и приказы** — заказ, отмена, скачивание справок и просмотр приказов (Mini App)
- **ИИ-помощник** — ответы на вопросы по расписанию (`/ask ...` или `Бот: ...`)

## Стек

- Python 3.12, `aiogram` 3, `FastAPI`, `uvicorn`
- `httpx`, `BeautifulSoup4`, `lxml`, `selenium` (опциональный fallback на браузер)
- `openai` SDK (Google Gemini, OpenAI или совместимые API)
- `cryptography` (Fernet) + опциональное хранение сессий в Upstash Redis

## Быстрый старт

```bash
python -m venv venv
# Windows: venv\Scripts\activate
# Linux/macOS: source venv/bin/activate

pip install -r requirements.txt
```

Создайте файл `.env` (минимум с `BOT_TOKEN`) и запустите:

```bash
python -m altgu_bot
```

### Переменные окружения

| Переменная | Обязательна | По умолчанию | Описание |
|---|---|---|---|
| `BOT_TOKEN` | Да | — | Токен Telegram-бота |
| `GEMINI_API_KEY` | Нет | — | Ключ Google Gemini для ИИ-помощника |
| `OPENAI_API_KEY` | Нет | — | Ключ OpenAI (или совместимого API) |
| `UPSTASH_REDIS_REST_URL` | Нет | — | URL Upstash Redis для хранения сессий |
| `UPSTASH_REDIS_REST_TOKEN` | Нет | — | Токен Upstash Redis |
| `PORTAL_URL` | Нет | `https://lk.asu.ru` | Базовый URL портала |
| `FETCH_MODE` | Нет | `auto` | Режим загрузки: `auto`, `http` или `selenium` |
| `TIMEZONE` | Нет | `Asia/Barnaul` | Часовой пояс для ИИ и учебного плана |
| `WEBAPP_PORT` | Нет | `8000` | Порт FastAPI / Mini App |

## Docker

```bash
# HTTP-режим (лёгкий образ)
docker build -t altgu-bot .
docker run --env-file .env -p 8000:8000 altgu-bot

# С Chromium и Selenium
docker build -f Dockerfile.selenium -t altgu-bot-selenium .
```

## Тесты

```bash
pip install -r requirements-dev.txt
pytest
```
