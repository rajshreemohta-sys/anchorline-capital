"""Live smoke test with your real keys from .env. Read-only: places no orders. Never prints a secret."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config  # noqa: E402  (loads .env)
from app import broker as bm, decide, db  # noqa: E402


def step(name, fn):
    try:
        print(f"OK    {name}: {fn()}")
    except Exception as e:
        print(f"FAIL  {name}: {type(e).__name__}: {config.scrub(e)[:200]}")


db.init_schema()
bm.assert_paper_url(config.env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"))
b = None
try:
    b = bm.get_broker()
except Exception as e:
    print("FAIL  broker:", config.scrub(e)[:200])
if b:
    step("alpaca account (paper)", lambda: (lambda a: f"{a['account_number']} status={a['status']} equity={a['equity']:,.2f}")(b.account()))
    step("market clock", lambda: (lambda c: f"open={c['is_open']} next_open={c['next_open']}")(b.clock()))
    step("trading calendar", lambda: [str(d) for d in b.trading_days(__import__('datetime').date(2026, 12, 14), __import__('datetime').date(2026, 12, 18))])
    step("AAPL price (iex)", lambda: b.last_price("AAPL"))
    step("AAPL avg daily volume (sip)", lambda: b.avg_daily_volume("AAPL"))
    step("alpaca news", lambda: f"{len(b.news(config.ALLOWLIST, 10))} items")
step("gemini json call", lambda: decide.call_llm("Reply with ticker AAPL, side buy, confidence 0.5, thesis 'test thesis words here', news_url 'x'.",
     "Return JSON only.", decide.DECISION_SCHEMA, "smoke") and "model answered, schema ok")
if config.env("DATABASE_URL"):
    step("database", lambda: (db.init_schema(), "connected, schema ready")[1])
else:
    print("INFO  DATABASE_URL not set: local SQLite will be used")
