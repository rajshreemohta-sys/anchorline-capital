"""Every trading rule in one place. Reads the ACTIVE config row on every call, never constants."""
from __future__ import annotations

from datetime import datetime

from . import broker as broker_mod
from . import config, db, timeutil
from . import configstore


def gather_context(broker=None) -> dict:
    """Snapshot of account, positions, clock and today's activity. Alpaca is the source of truth."""
    broker = broker or broker_mod.get_broker()
    acct = broker.account()
    positions = broker.positions()
    clock = broker.clock()
    ts: datetime = clock["timestamp"]
    et = timeutil.et(ts)
    mins_since_open = (et.hour * 60 + et.minute) - (9 * 60 + 30)
    mins_to_close = (clock["next_close"] - ts).total_seconds() / 60 if clock["is_open"] else None
    today = et.date().isoformat()

    pend = db.query("SELECT * FROM pending_orders")
    held = {p["symbol"] for p in positions}
    held |= {r["ticker"] for r in db.query("SELECT ticker FROM trades WHERE status IN ('open','closing')")}
    held |= {r["ticker"] for r in pend}
    opens_today = db.one("SELECT COUNT(*) AS n FROM trades WHERE entry_day = ?", (today,))["n"]
    opens_today += len([p for p in pend if p["day"] == today])
    news_today = {r["news_id"] for r in db.query("SELECT news_id FROM trades WHERE entry_day = ?", (today,))}
    news_today |= {p["news_id"] for p in pend if p["day"] == today}
    pending_notional = sum(p["notional"] or 0 for p in pend)
    return {
        "equity": acct["equity"], "cash": acct["cash"], "positions": positions, "held": held,
        "pos_value": {p["symbol"]: p["market_value"] for p in positions},
        "open_count": len(held), "opens_today": opens_today, "news_today": news_today,
        "pending_notional": pending_notional, "is_open": clock["is_open"], "now": ts, "today": et.date(),
        "mins_since_open": mins_since_open, "mins_to_close": mins_to_close,
    }


def trade_notional(ctx: dict, cfg: dict) -> float:
    pct = min(cfg["trade_size_pct"], cfg["max_position_pct"], config.HARD_MAX_POSITION_PCT)
    return round(ctx["equity"] * pct / 100.0, 2)


def evaluate(c: dict, ctx: dict, cfg: dict, broker=None) -> list[dict]:
    """Return the list of failed rules (empty list means the trade passes).

    c needs: ticker, source_weight, news_id and, for the full gate, confidence.
    Source weight ranks candidates and gates at 0.20. It is never multiplied into the confidence threshold.
    """
    broker = broker or broker_mod.get_broker()
    t = c["ticker"]
    fails: list[dict] = []

    def fail(rule: str, **detail):
        fails.append({"rule": rule, "detail": detail})

    # 11. paused
    if cfg["paused"]:
        fail("paused", paused=True)
    # 12. market open (plus pilot window and open/close buffers, hard-coded safety)
    if not ctx["is_open"]:
        fail("market_closed")
    else:
        if ctx["mins_since_open"] < config.OPEN_SKIP_MINUTES:
            fail("first_minutes_after_open", minutes_since_open=ctx["mins_since_open"])
        if ctx["mins_to_close"] is not None and ctx["mins_to_close"] <= config.NO_NEW_OPEN_LAST_MINUTES:
            fail("too_close_to_close", minutes_to_close=round(ctx["mins_to_close"]))
    if not (config.PILOT_FIRST_DAY <= ctx["today"] <= config.PILOT_LAST_DAY):
        fail("outside_pilot_window", today=str(ctx["today"]))
    # 5. universe
    if t not in config.ALLOWLIST:
        fail("not_in_allowlist")
    if t in (cfg["blocked_tickers"] or []):
        fail("blocked_ticker")
    if cfg["watchlist_only"] and t not in cfg["watchlist_only"]:
        fail("not_in_watchlist_only", watchlist=cfg["watchlist_only"])
    # 1. confidence (source weight is NOT multiplied in)
    if c.get("confidence") is not None and c["confidence"] < cfg["min_confidence"]:
        fail("low_confidence", confidence=c["confidence"], min_confidence=cfg["min_confidence"])
    # 2. source weight
    if c["source_weight"] < config.MIN_SOURCE_WEIGHT:
        fail("source_weight_too_low", weight=round(c["source_weight"], 2), minimum=config.MIN_SOURCE_WEIGHT)
    # 10. duplicates
    if c["news_id"] in ctx["news_today"]:
        fail("news_item_already_traded_today", news_id=c["news_id"])
    if t in ctx["held"]:
        fail("duplicate_open_position")
    # 8, 9. counts
    if ctx["open_count"] >= cfg["max_open_positions"]:
        fail("max_open_positions", open=ctx["open_count"], limit=cfg["max_open_positions"])
    if ctx["opens_today"] >= cfg["daily_trade_cap"]:
        fail("daily_trade_cap", opens_today=ctx["opens_today"], cap=cfg["daily_trade_cap"])
    # 3, 4. price and volume
    price = broker.last_price(t)
    if price is None:
        fail("price_unavailable")
    elif not (config.MIN_PRICE <= price <= config.MAX_PRICE):
        fail("price_out_of_range", price=round(price, 2), low=config.MIN_PRICE, high=config.MAX_PRICE)
    adv = broker.avg_daily_volume(t)
    if adv is None:
        fail("volume_unavailable")
    elif adv <= config.MIN_AVG_VOLUME:
        fail("avg_volume_too_low", avg_volume=int(adv), minimum=config.MIN_AVG_VOLUME)
    # 6, 7. size and cash, checked as if the order had filled
    notional = trade_notional(ctx, cfg)
    ceiling = min(cfg["max_position_pct"], config.HARD_MAX_POSITION_PCT)
    after_value = ctx["pos_value"].get(t, 0.0) + notional
    after_pct = after_value / ctx["equity"] * 100 if ctx["equity"] else 100
    if after_pct > ceiling + 1e-9:
        fail("max_position_pct", after_pct=round(after_pct, 2), ceiling=ceiling)
    cash_after = ctx["cash"] - ctx["pending_notional"] - notional
    floor = ctx["equity"] * cfg["cash_floor_pct"] / 100
    if cash_after < floor:
        fail("cash_floor", cash_after=round(cash_after, 2), floor=round(floor, 2))
    return fails


def log_rejection(c: dict, fails: list[dict], cfg: dict) -> None:
    first = fails[0]
    db.insert("rejections", {
        "ts": timeutil.iso(), "ticker": c["ticker"], "rule": first["rule"],
        "detail": db.jdump({"failed_rules": [f["rule"] for f in fails], "values": {f["rule"]: f["detail"] for f in fails},
                            "confidence": c.get("confidence"), "source": c.get("source")}),
        "news_id": c.get("news_id"), "config_version": cfg["_version"]})


# rules that only reflect "not now" and should not use up the news item
TEMPORARY_RULES = {"paused", "market_closed", "first_minutes_after_open", "too_close_to_close", "daily_trade_cap",
                   "max_open_positions", "cash_floor", "duplicate_open_position", "price_unavailable",
                   "volume_unavailable", "outside_pilot_window"}
