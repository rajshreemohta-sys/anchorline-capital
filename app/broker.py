"""Alpaca paper broker. Trading through alpaca-py, market data and news through the REST API.

The rest of the app only talks to the small interface of `AlpacaBroker`, so tests swap in a fake.
Alpaca positions and orders are the source of truth.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone

import requests

from . import config, timeutil

_broker = None


def get_broker():
    global _broker
    if _broker is None:
        _broker = AlpacaBroker()
    return _broker


def set_broker(b) -> None:
    global _broker
    _broker = b


def _enum(x) -> str:
    v = getattr(x, "value", x)
    s = str(v)
    return s.split(".")[-1].lower()


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def assert_paper_url(url: str) -> None:
    if "paper-api" not in (url or ""):
        raise SystemExit("Refusing to start: ALPACA_BASE_URL must contain 'paper-api' (paper trading only).")


class AlpacaBroker:
    def __init__(self) -> None:
        assert_paper_url(config.env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"))
        from alpaca.trading.client import TradingClient

        self.key = config.env("ALPACA_KEY")
        self.secret = config.env("ALPACA_SECRET")
        base = config.env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets").rstrip("/")
        if base.endswith("/v2"):
            base = base[:-3]
        self.tc = TradingClient(self.key, self.secret, paper=True, url_override=base)
        self.http = requests.Session()
        self.http.headers.update({"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret})
        self._adv_cache: dict[str, tuple[str, float]] = {}
        self._px_cache: dict[str, tuple[float, float]] = {}

    # --- account / clock / calendar -------------------------------------------------------
    def account(self) -> dict:
        a = self.tc.get_account()
        return {
            "equity": _f(a.equity), "cash": _f(a.cash), "buying_power": _f(getattr(a, "buying_power", 0)),
            "account_number": str(getattr(a, "account_number", "")), "status": _enum(a.status),
        }

    def clock(self) -> dict:
        c = self.tc.get_clock()
        return {"is_open": bool(c.is_open), "timestamp": c.timestamp, "next_open": c.next_open,
                "next_close": c.next_close}

    def trading_days(self, start: date, end: date) -> list[date]:
        from alpaca.trading.requests import GetCalendarRequest

        cal = self.tc.get_calendar(GetCalendarRequest(start=start, end=end))
        out = []
        for d in cal:
            dd = d.date
            if isinstance(dd, datetime):
                dd = dd.date()
            elif isinstance(dd, str):
                dd = date.fromisoformat(dd[:10])
            out.append(dd)
        return sorted(out)

    # --- positions / orders -----------------------------------------------------------------
    def positions(self) -> list[dict]:
        out = []
        for p in self.tc.get_all_positions():
            out.append({
                "symbol": p.symbol, "qty": _f(p.qty), "avg_entry": _f(p.avg_entry_price),
                "current_price": _f(p.current_price), "market_value": _f(p.market_value),
                "unrealized_pl": _f(p.unrealized_pl),
            })
        return out

    @staticmethod
    def _order(o) -> dict:
        return {
            "id": str(o.id), "client_order_id": o.client_order_id, "symbol": o.symbol, "status": _enum(o.status),
            "side": _enum(o.side), "qty": _f(o.qty), "filled_qty": _f(o.filled_qty),
            "filled_avg_price": _f(o.filled_avg_price) if o.filled_avg_price is not None else None,
            "filled_at": o.filled_at.isoformat() if getattr(o, "filled_at", None) else None,
        }

    def buy_notional(self, symbol: str, notional: float, client_order_id: str) -> dict:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        req = MarketOrderRequest(symbol=symbol, notional=round(notional, 2), side=OrderSide.BUY,
                                 time_in_force=TimeInForce.DAY, client_order_id=client_order_id)
        return self._order(self.tc.submit_order(req))

    def close_position(self, symbol: str) -> dict:
        return self._order(self.tc.close_position(symbol))

    def get_order(self, order_id: str) -> dict | None:
        try:
            return self._order(self.tc.get_order_by_id(order_id))
        except Exception as e:
            if getattr(e, "status_code", None) == 404:
                return None
            raise

    def get_order_by_client_id(self, cid: str) -> dict | None:
        try:
            return self._order(self.tc.get_order_by_client_id(cid))
        except Exception as e:
            if getattr(e, "status_code", None) == 404:
                return None
            raise

    def recent_sells(self, symbol: str, after_iso: str) -> list[dict]:
        from alpaca.trading.enums import OrderSide, QueryOrderStatus
        from alpaca.trading.requests import GetOrdersRequest

        req = GetOrdersRequest(status=QueryOrderStatus.CLOSED, symbols=[symbol], side=OrderSide.SELL, limit=50,
                               after=timeutil.parse(after_iso))
        return [self._order(o) for o in self.tc.get_orders(req)]

    # --- market data (REST) -----------------------------------------------------------------
    def _get(self, path: str, params: dict) -> dict:
        r = self.http.get(config.ALPACA_DATA_URL + path, params=params, timeout=20)
        r.raise_for_status()
        return r.json()

    def last_price(self, symbol: str) -> float | None:
        hit = self._px_cache.get(symbol)
        if hit and time.time() - hit[0] < 120:
            return hit[1]
        px = None
        try:
            j = self._get(f"/v2/stocks/{symbol}/trades/latest", {"feed": "iex"})
            px = _f(j.get("trade", {}).get("p"), 0.0) or None
        except Exception:
            px = None
        if px is None:
            try:
                j = self._get(f"/v2/stocks/{symbol}/bars/latest", {"feed": "iex"})
                px = _f(j.get("bar", {}).get("c"), 0.0) or None
            except Exception:
                px = None
        if px:
            self._px_cache[symbol] = (time.time(), px)
        return px

    def price_at(self, symbol: str, iso_ts: str) -> float | None:
        """Last traded price at or before iso_ts (the moment the news came out). None if unknown."""
        try:
            t = timeutil.parse(iso_ts)
            j = self._get(f"/v2/stocks/{symbol}/bars",
                          {"timeframe": "5Min", "start": (t - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                           "end": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "limit": 1, "sort": "desc", "feed": "iex",
                           "adjustment": "raw"})
            bars = j.get("bars") or []
            return _f(bars[0]["c"], 0.0) or None if bars else None
        except Exception:
            return None

    def avg_daily_volume(self, symbol: str) -> float | None:
        today = timeutil.today_et().isoformat()
        hit = self._adv_cache.get(symbol)
        if hit and hit[0] == today:
            return hit[1]
        end = (timeutil.now() - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        start = (timeutil.now() - timedelta(days=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            j = self._get(f"/v2/stocks/{symbol}/bars",
                          {"timeframe": "1Day", "start": start, "end": end, "limit": 30, "feed": "sip",
                           "adjustment": "raw"})
            vols = [b["v"] for b in j.get("bars") or []][-20:]
            if not vols:
                return None
            adv = sum(vols) / len(vols)
            self._adv_cache[symbol] = (today, adv)
            return adv
        except Exception:
            return None

    def news(self, symbols: list[str], limit: int = 50) -> list[dict]:
        start = (timeutil.now() - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        j = self._get("/v1beta1/news", {"symbols": ",".join(symbols), "limit": limit, "sort": "desc",
                                         "start": start, "include_content": "false"})
        return j.get("news") or []
