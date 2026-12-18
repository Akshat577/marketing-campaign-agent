# Autonomous Marketing Campaign Agent

A full-stack Marketing Campaign Agent web app that plans product launch campaigns, calculates unit economics and profit targets, generates multi-channel creatives (Meta Facebook, Meta Instagram, Google Ads, Email, and SMS) with live tracking links, and tracks audience reach, interest, conversions, and net profit.

## Run Locally

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8010 --reload
```

Then open `http://127.0.0.1:8010` in your browser.

## Run Tests

```bash
pytest -v
```
