"""Exits: stop, target, hard close by trading days, Friday flatten. Trading days come from Alpaca's calendar."""
from __future__ import annotations

import time
from datetime import date

from . import broker as broker_mod
from . import config, db, timeutil, trust

TERMINAL = {"filled", "canceled", "expired", "rejected", "done_for_day"}


def trading_day_index(entry_day: date, today: date, broker=None) -> int:
    """Entry day counts as day 1. Uses the broker calendar, never date arithmetic."""
    broker = broker or broker_mod.get_broker()
    days = [d for d in broker.trading_days(entry_day, today) if d <= today]
    if entry_day not in days:
        days.append(entry_day)
    return len(set(days))


def exit_reason(t: dict, price: float, cfg: dict, ctx: dict, broker) -> str | None:
    entry_day = date.fromisoformat(t["entry_day"])
    mtc = ctx["mins_to_close"]
    # Friday flatten (and anything still open after the pilot window ends)
    if ctx["today"] > config.PILOT_LAST_DAY:
        return "friday_flatten"
    if ctx["today"] == config.PILOT_LAST_DAY and mtc is not None and mtc <= config.FRIDAY_FLATTEN_MINUTES_BEFORE_CLOSE:
        return "friday_flatten"
    if cfg.get("close_all_before") and (t.get("config_version") or 0) < cfg["close_all_before"]:
        return "email_instruction"
    pnl_pct = (price - t["fill_price"]) / t["fill_price"] * 100 if t["fill_price"] else 0.0
    if pnl_pct <= -cfg["stop_loss_pct"]:
        return "stop"
    if pnl_pct >= cfg["take_profit_pct"]:
        return "target"
    hold = min(cfg["max_hold_days"], config.HARD_MAX_HOLD_DAYS)
    idx = trading_day_index(entry_day, ctx["today"], broker)
    if hold == 1:
        if idx >= 2 or (idx == 1 and mtc is not None and mtc <= config.HOLD1_EXIT_MINUTES_BEFORE_CLOSE):
            return "time"
    elif idx >= hold:
        return "time"  # sell at the open of trading day `hold`
    return None


def manage_exits(cfg: dict, ctx: dict, broker=None) -> list[dict]:
    broker = broker or broker_mod.get_broker()
    if not ctx["is_open"]:
        return []
    prices = {p["symbol"]: p["current_price"] for p in ctx["positions"]}
    done = []
    for t in db.query("SELECT * FROM trades WHERE status = 'open'"):
        px = prices.get(t["ticker"])
        if px is None or px <= 0:
            continue
        try:
            reason = exit_reason(t, px, cfg, ctx, broker)
        except Exception as e:
            db.log_event("manage", f"exit check failed for {t['ticker']}: {config.scrub(e)[:150]}", "warn")
            continue
        if reason:
            try:
                done.append(exit_trade(t, reason, broker, ctx["today"]))
            except Exception as e:
                db.log_event("manage", f"exit order failed for {t['ticker']}: {config.scrub(e)[:150]}", "error")
    return done


def exit_trade(t: dict, reason: str, broker, today: date) -> dict:
    # claim the trade so two ticks cannot both sell it
    if db.execute("UPDATE trades SET status = 'closing', exit_reason = ? WHERE id = ? AND status = 'open'",
                  (reason, t["id"])) == 0:
        return {"trade": t["id"], "skipped": True}
    try:
        order = broker.close_position(t["ticker"])
    except Exception:
        db.execute("UPDATE trades SET status = 'open', exit_reason = NULL WHERE id = ?", (t["id"],))
        raise
    db.execute("UPDATE trades SET exit_order_id = ? WHERE id = ?", (order["id"], t["id"]))
    for _ in range(12):
        if order["status"] in TERMINAL:
            break
        time.sleep(1.5)
        order = broker.get_order(order["id"]) or order
    if order["status"] == "filled" and order.get("filled_avg_price"):
        finalize_exit(t["id"], order, today)
    else:
        db.log_event("manage", f"exit order for {t['ticker']} not filled yet (status {order['status']}), reconcile will finish it")
    return {"trade": t["id"], "ticker": t["ticker"], "reason": reason}


def finalize_exit(trade_id: str, order: dict, today: date | None = None, reason: str | None = None) -> None:
    t = db.one("SELECT * FROM trades WHERE id = ?", (trade_id,))
    if not t or t["status"] == "closed":
        return
    px = order["filled_avg_price"]
    qty = t["qty"]
    pnl_usd = (px - t["fill_price"]) * qty
    pnl_pct = (px - t["fill_price"]) / t["fill_price"] * 100 if t["fill_price"] else 0.0
    exit_day = today or timeutil.today_et()
    try:
        days = trading_day_index(date.fromisoformat(t["entry_day"]), exit_day)
    except Exception:
        days = None
    db.update("trades", "id", trade_id, {
        "status": "closed", "exit_ts": timeutil.iso(), "exit_price": px, "pnl_usd": round(pnl_usd, 2),
        "pnl_pct": round(pnl_pct, 3), "days_held": days, "exit_order_id": order["id"],
        "exit_reason": t["exit_reason"] or reason or "closed_at_broker"})
    db.log_event("manage", f"closed {t['ticker']} {pnl_pct:+.2f}% ({t['exit_reason'] or reason}) trade {trade_id}")
    trust.on_close(t["source"], pnl_pct, trade_id)
