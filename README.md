# Autonomous Marketing Campaign Agent (LangGraph + FastAPI + SQLAlchemy)

Production-oriented multi-agent marketing automation platform orchestrated with **LangGraph**, **FastAPI**, **SQLAlchemy 2.0** (PostgreSQL-ready with SQLite local fallback), and **Gemini LLM** support.

## Multi-Agent Workflow

1. **Campaign Planning Agent** — Calculates gross margins, break-even units/ROAS, target CAC, geo-targeted audience segments, and channel budget allocation across Meta Ads, Google Ads, Email, and SMS.
2. **Creative Generation Agent** — Produces ad copy, headlines, descriptions, HTML emails, SMS templates, SVG ad posters, structured **creative briefs**, and **UTM-parameterized tracking links**.
3. **Human Approval Gate** — LangGraph `interrupt()` pauses execution (`awaiting_approval`) until an operator approves or requests revisions.
4. **Campaign Execution Agent** — Dispatches via provider adapters (`MetaMarketingAdapter`, `GoogleAdsAdapter`, `EmailProviderAdapter`, `SmsProviderAdapter`), using live APIs when credentials are configured or sandbox simulation otherwise.
5. **Analytics & Optimization Feedback Agent** — Tracks targeted vs. actual reach, clicks & engagement, leads, conversions, revenue, spend, profit, **ROAS**, and **CAC**, diagnoses underperforming channels/creatives, and applies budget shifts & creative refreshes.

## Quick Start

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8010 --reload
```

To use **PostgreSQL**, start Postgres (e.g. `docker compose up -d` or local Postgres) and set `DATABASE_URL` in `.env`.

## Run Tests

```bash
python3 -m pytest -v
```
