import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

os.environ["ANCHORLINE_TEST"] = "1"
os.environ.setdefault("ALPACA_BASE_URL", "https://paper-api.alpaca.markets")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import broker as broker_mod  # noqa: E402
from app import config, configstore, db, decide, links, mailer, timeutil, trust  # noqa: E402

NY = timeutil.NY


def et(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm, tzinfo=NY).astimezone(timezone.utc)


class FakeBroker:
    """In-memory Alpaca stand-in. Fills market orders instantly at the current fake price."""

    def __init__(self):
        self.cash = 100_000.0
        self.pos = {}      # sym -> {"qty", "avg"}
        self.prices = {}   # sym -> price (default 100)
        self.adv = {}
        self.orders = {}
        self.n = 0
        self.fail_account = False
        self.fail_buy = False

    def px(self, s):
        return self.prices.get(s, 100.0)

    def account(self):
        if self.fail_account:
            raise RuntimeError("401 unauthorized (wrong key)")
        eq = self.cash + sum(p["qty"] * self.px(s) for s, p in self.pos.items())
        return {"equity": eq, "cash": self.cash, "buying_power": self.cash, "account_number": "PA123", "status": "active"}

    def clock(self):
        now = timeutil.now()
        local = now.astimezone(NY)
        is_open = local.weekday() < 5 and (9, 30) <= (local.hour, local.minute) < (16, 0)
        close = local.replace(hour=16, minute=0, second=0, microsecond=0)
        if local >= close:
            close += timedelta(days=1)
        return {"is_open": is_open, "timestamp": now, "next_open": close, "next_close": close.astimezone(timezone.utc)}

    def trading_days(self, a, b):
        d, out = a, []
        while d <= b:
            if d.weekday() < 5:
                out.append(d)
            d += timedelta(days=1)
        return out

    def positions(self):
        return [{"symbol": s, "qty": p["qty"], "avg_entry": p["avg"], "current_price": self.px(s),
                 "market_value": p["qty"] * self.px(s), "unrealized_pl": p["qty"] * (self.px(s) - p["avg"])}
                for s, p in self.pos.items()]

    def _order(self, side, sym, qty, px, cid=None):
        self.n += 1
        o = {"id": f"o{self.n}", "client_order_id": cid or f"c{self.n}", "symbol": sym, "status": "filled", "side": side,
             "qty": qty, "filled_qty": qty, "filled_avg_price": px, "filled_at": timeutil.iso()}
        self.orders[o["id"]] = o
        return o

    def buy_notional(self, symbol, notional, client_order_id):
        if self.fail_buy:
            raise RuntimeError("order rejected")
        px = self.px(symbol)
        qty = round(notional / px, 6)
        self.cash -= qty * px
        p = self.pos.setdefault(symbol, {"qty": 0.0, "avg": px})
        p["qty"] += qty
        return self._order("buy", symbol, qty, px, client_order_id)

    def close_position(self, symbol):
        p = self.pos.pop(symbol)
        px = self.px(symbol)
        self.cash += p["qty"] * px
        return self._order("sell", symbol, p["qty"], px)

    def get_order(self, oid):
        return self.orders.get(oid)

    def get_order_by_client_id(self, cid):
        return next((o for o in self.orders.values() if o["client_order_id"] == cid), None)

    def recent_sells(self, symbol, after):
        return [o for o in self.orders.values() if o["side"] == "sell" and o["symbol"] == symbol]

    def last_price(self, s):
        return self.prices.get(s, 100.0)

    def avg_daily_volume(self, s):
        return self.adv.get(s, 5_000_000)

    def price_at(self, s, iso_ts):
        return getattr(self, "before", {}).get(s, self.prices.get(s, 100.0))

    def news(self, symbols, limit=50):
        return []


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db.use_url(f"sqlite:///{tmp_path / 't.db'}")
    db.init_schema()
    configstore.seed()
    trust.seed()
    fb = FakeBroker()
    broker_mod.set_broker(fb)
    sent = []
    monkeypatch.setattr(mailer, "transport", lambda msg: sent.append(msg))
    monkeypatch.setattr(links, "finalize_async", lambda tid: None)
    monkeypatch.setattr(links, "preflight", lambda url: (True, "ok"))
    monkeypatch.setattr(config, "env_float", lambda n, d=0.0: 1.0 if "PRICE" in n else 0.0)
    timeutil.set_clock(lambda: et(2026, 12, 15, 10, 30))   # Tue 15 Dec, 10:30 ET
    yield type("Env", (), {"broker": fb, "sent": sent})
    timeutil.set_clock(None)
    broker_mod.set_broker(None)
    db.close_all()


def add_news(headline="Apple raises full-year guidance after record quarter", source="alpaca", ticker="AAPL",
             url="https://example.com/news/apple-guidance"):
    from app import news
    news.store_items([{"source": source, "headline": headline, "summary": "Apple raised guidance.", "url": url,
                       "carried": [ticker], "published_at": timeutil.iso()}])
    return db.one("SELECT * FROM news_items ORDER BY id DESC LIMIT 1")


def fake_llm_buy(confidence=0.8, thesis="Apple raised full-year guidance, signalling stronger demand and likely upward estimate revisions."):
    def _gen(prompt, system, schema, timeout=45):
        url = [l for l in prompt.splitlines() if l.startswith("URL: ")][0][5:]
        tick = prompt.splitlines()[0].split(": ")[1].split(",")[0].strip()
        return {"text": json.dumps({"ticker": tick, "side": "buy", "confidence": confidence, "thesis": thesis,
                                    "news_url": url}), "tokens_in": 500, "tokens_out": 60}
    return _gen
