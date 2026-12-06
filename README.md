# CupidBot — AI Profile Audit Telegram Bot & FastAPI Admin

A full-stack, containerized Telegram lead-magnet bot and web administration platform combining **aiogram 3**, **FastAPI**, **Redis / RQ workers**, **PostgreSQL**, **n8n**, and **WeasyPrint**.

Users upload profile photos in Telegram; the bot groups media albums, dispatches AI vision/LLM evaluation jobs via an asynchronous RQ worker queue, generates a custom 3-page infographic PDF report, and runs configurable retention/follow-up nudges.

## Architecture

```mermaid
flowchart LR
    TG[Telegram Users] -->|Photos & Commands| Bot[aiogram 3 Bot]
    Bot -->|Enqueue analysis job| Redis[(Redis / RQ Queue)]
    Redis -->|Consume job| Worker[cupidbot-worker]
    Worker -->|LLM / Vision API| AI[AI Analysis Pipeline]
    Worker -->|Render 3-page HTML/CSS| PDF[WeasyPrint PDF Engine]
    Worker -->|Send report & nudges| TG
    Admin[FastAPI Admin Panel] -->|Manage prompts, limits, users| DB[(PostgreSQL)]
    Bot -->|State, credits, history| DB
    N8N[n8n Queue Mode] -.->|Optional workflow orchestration| DB
```

## Key Features

- **Telegram Bot (`aiogram 3`):** Media-group photo batching, inline keyboard navigation, channel subscription gating, and per-user credit limits.
- **Background Job Processing (`Redis` + `RQ`):** Decouples heavy LLM inference and PDF rendering from the Telegram webhook/polling loop.
- **3-Page Dynamic PDF Reports (`WeasyPrint`):** Custom HTML/CSS templates (`pdf_style.css`, bundled Montserrat fonts, SVG wireframe graphics) with toggleable report blocks from the admin panel.
- **FastAPI Admin Dashboard:** Real-time API balance monitoring, user & historical media tracking, customizable bot messages, system prompt editor, meme asset manager, and auto-nudge scheduler (`APScheduler`).
- **Docker Compose Stack:** Multi-container setup including `postgres`, `redis`, `n8n` (queue mode + worker), `cupidbot`, `cupidbot-worker`, and Nginx Proxy Manager (`npm`).

## Quick Start

```bash
# 1. Clone repository
git clone https://github.com/Vadosishe/cupidsbot.git
cd cupidsbot

# 2. Configure environment variables
cp .env.example .env
# Edit .env with your TG_BOT_TOKEN, TAVIO_API_KEY, Postgres credentials, and admin login

# 3. Launch the full stack
docker compose up -d --build
```

## Documentation

See [`bot_architecture.md`](bot_architecture.md) for the database ER diagram, state machine details, and retention funnel design (in Russian). Also includes the exportable [`dating_bot_workflow.json`](dating_bot_workflow.json) n8n workflow.

## License

[MIT](LICENSE)
