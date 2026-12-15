# Anchorline Capital: news-driven paper-trading pilot

Autonomous, news-driven, long-only paper trading of 60 US large caps through an Alpaca **paper** account.
Pilot window: Mon 14 to Fri 18 Dec 2026. Every trade carries a written reason and the news link it came from.

Paper only. The app refuses to start unless `ALPACA_BASE_URL` contains `paper-api`. Not investment advice.

## Rubric to code

| # | Requirement | Where |
|---|---|---|
| 1 | Runs alone every US trading day | `app/scheduler.py` (APScheduler, New York time) plus `/tick` in `app/main.py` driven by cron-job.org; both call `jobs.tick`, one 5-minute bucket per run |
| 2 | 20 round trips by Friday | up to 6 opens a day (`gate.py`), Friday flatten (`manage.py`), counter on `/anand` |
| 3 | Reason + news link on every trade | `decide.py` (URL must equal one we passed in), `trade.py`, `links.py` |
| 4 | Closed within 3 trading days | `manage.exit_reason`, trading days from Alpaca `/v2/calendar` |
| 5 | No stock above 10% | `gate.evaluate` rule `max_position_pct` (hard ceiling 10, order sized down to the ceiling) |
| 6 | Cash never runs out | `gate.evaluate` rule `cash_floor`, checked as if the order had filled |
| 7 | Source weights learn | `trust.py`, `weight_history`, table on `/karthik` |
| 8 | Nightly email, quiet days too | `report.py`, 19:00 IST, catch-up in every tick if the host was asleep |
| 9 | Three dashboard views | `/karthik`, `/family` and `/family/1..14`, `/anand` |
| 10 | Obey Karthik's email, ignore others | `mail_in.py` (sender gate, DKIM/SPF, LLM parse, Pydantic bounds, versions) |
| 11 | Links must open | `links.py`: pre-order check, Wayback archive, nightly re-check, both links shown |

## How a tick works
`/tick?token=...` (every 5 minutes, 24/7) → reconcile with Alpaca → equity snapshot → exits (stop, target, trading-day close, Friday flatten) → inbox poll → ingest (every 15 min, 24/7) → nightly report catch-up → if the market is open and 5+ minutes past the open: rank candidates by source weight, one LLM call each, gate, order. Every step is wrapped; a failure logs one line and the loop continues.

## Config knobs (email can change these, within bounds)
`max_position_pct 1-10`, `cash_floor_pct 10-80`, `max_open_positions 1-10`, `max_hold_days 1-3`, `min_confidence 0.30-0.90`, `trade_size_pct 1-5`, `daily_trade_cap 1-6`, `paused`, `watchlist_only`, `blocked_tickers`, `stop_loss_pct 1-3`, `take_profit_pct 1-5`.
Hard-coded, not changeable by email: paper only, 10% ceiling, no leverage/shorts/options, 3-day ceiling, 60-name universe, logging, report recipient, the code.

Two safety rules beyond the brief, both in `config.py`: no new orders in the first 5 or last 20 minutes of a session, and none outside 14 to 18 Dec.

## Setup
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
cp .env.example .env     # fill in; never commit
.venv/bin/python -m pytest -q          # mocked Alpaca, LLM, SMTP; no network
.venv/bin/python scripts/check_feeds.py   # which of the six sources are alive
```
Local run without Postgres: leave `DATABASE_URL` unset (SQLite file), then `uvicorn app.main:app --reload`.

## Deployment checklist (manual)
1. Alpaca: sign up, choose **paper**, generate keys → `ALPACA_KEY`, `ALPACA_SECRET`.
2. A dedicated mailbox for the system (not squad_1's). Turn on 2-step verification and create an app password → `MAIL_ADDRESS`, `MAIL_APP_PASSWORD`. IMAP must be enabled.
3. Neon: create a project, copy the **pooled** connection string → `DATABASE_URL`.
4. Google AI Studio key → `LLM_API_KEY`; pick a model → `LLM_MODEL`; fill `LLM_PRICE_*` from its price list.
5. Render: new Web Service from the public GitHub repo (or use `render.yaml`), set every variable in `.env.example`, and set `PUBLIC_BASE_URL` to the service URL.
6. cron-job.org: GET `https://<service>/tick?token=<TICK_TOKEN>` every 5 minutes, 24/7.
7. UptimeRobot: monitors on `/` and `/karthik`, alert after 30 minutes.
8. Open `/anand`, `/karthik`, `/family`, `/health` and the GitHub repo in an incognito window on mobile data.
9. Send the key pair, system mailbox address and the two links to the assessors in the form they gave.

## Logs
`/export` (JSON, all tables), `/export?table=trades`, and `scripts/export_logs.py` (CSV + JSON).
