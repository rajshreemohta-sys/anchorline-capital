"""Entry orders, fill polling, trade logging, and reconciliation against Alpaca (the source of truth)."""
from __future__ import annotations

import time
import uuid
from datetime import date

from . import broker as broker_mod
from . import config, db, links, manage, timeutil

TERMINAL = manage.TERMINAL


def place_buy(item: dict, decision, notional: float, cfg: dict, broker=None) -> str | None:
    """Submit a notional market buy. client_order_id is our trade id, so a retry can never double up."""
    broker = broker or broker_mod.get_broker()
    tid = "tr-" + uuid.uuid4().hex[:20]
    ctx = {"ticker": decision.ticker, "source": item["source"], "headline": item["headline"], "url": item["url"],
           "reason": decision.thesis, "confidence": decision.confidence, "config_version": cfg["_version"],
           "news_id": item["id"]}
    db.insert("pending_orders", {"client_order_id": tid, "ts": timeutil.iso(), "ticker": decision.ticker,
                                 "news_id": item["id"], "notional": notional, "context": db.jdump(ctx),
                                 "day": timeutil.today_et().isoformat()})
    try:
        order = broker.buy_notional(decision.ticker, notional, tid)
    except Exception as e:
        db.execute("DELETE FROM pending_orders WHERE client_order_id = ?", (tid,))
        db.log_event("trade", f"order rejected by broker for {decision.ticker}: {config.scrub(e)[:200]}", "error")
        return None
    for _ in range(14):
        if order["status"] in TERMINAL or (order["status"] == "partially_filled" and order["filled_qty"] > 0):
            break
        time.sleep(1.5)
        order = broker.get_order_by_client_id(tid) or order
    return finalize_entry(tid, order)


def finalize_entry(tid: str, order: dict) -> str | None:
    p = db.one("SELECT * FROM pending_orders WHERE client_order_id = ?", (tid,))
    if not p:
        return tid if db.one("SELECT id FROM trades WHERE id = ?", (tid,)) else None
    if order["filled_qty"] > 0 and order.get("filled_avg_price"):
        c = db.jload(p["context"], {})
        row = {
            "id": tid, "ts_open": timeutil.iso(), "ticker": p["ticker"], "side": "buy", "qty": order["filled_qty"],
            "fill_price": order["filled_avg_price"], "notional": round(order["filled_qty"] * order["filled_avg_price"], 2),
            "source": c["source"], "headline": c["headline"], "url": c["url"], "url_status": None, "link_ok": None,
            "archive_url": None, "reason": c["reason"], "confidence": c["confidence"],
            "config_version": c["config_version"], "entry_order_id": order["id"], "entry_day": p["day"],
            "news_id": c["news_id"], "status": "open"}
        db.insert("trades", row, ignore_conflict=True)
        db.execute("DELETE FROM pending_orders WHERE client_order_id = ?", (tid,))
        db.log_event("trade", f"BUY {order['filled_qty']:.4f} {p['ticker']} @ {order['filled_avg_price']:.2f} "
                              f"(source {c['source']}, config v{c['config_version']}) trade {tid}")
        links.finalize_async(tid)
        return tid
    if order["status"] in TERMINAL:
        db.execute("DELETE FROM pending_orders WHERE client_order_id = ?", (tid,))
        db.log_event("trade", f"order for {p['ticker']} ended {order['status']} with no fill, nothing logged", "warn")
    return None


def _discrepancy(kind: str, detail: str) -> None:
    if db.one("SELECT id FROM discrepancies WHERE kind = ? AND detail = ? AND ts >= ?", (kind, detail, timeutil.minus(86400))):
        return
    db.insert("discrepancies", {"ts": timeutil.iso(), "kind": kind, "detail": detail})
    db.log_event("reconcile", f"discrepancy {kind}: {detail}", "warn")


def reconcile(broker=None) -> list[dict]:
    """Fix our tables to match Alpaca. Returns the broker positions it saw."""
    broker = broker or broker_mod.get_broker()
    positions = broker.positions()
    by_sym = {p["symbol"]: p for p in positions}

    # 1. pending entry orders
    for p in db.query("SELECT * FROM pending_orders"):
        o = broker.get_order_by_client_id(p["client_order_id"])
        if o is None:
            age = timeutil.age_seconds(p["ts"]) or 0
            if age > 600:
                db.execute("DELETE FROM pending_orders WHERE client_order_id = ?", (p["client_order_id"],))
                _discrepancy("pending_order_missing", f"{p['ticker']} {p['client_order_id']} not found at broker")
            continue
        if o["status"] in TERMINAL or (o["status"] == "partially_filled" and o["filled_qty"] > 0):
            finalize_entry(p["client_order_id"], o)

    # 2. exits that were submitted but not yet seen filled
    for t in db.query("SELECT * FROM trades WHERE status = 'closing'"):
        o = broker.get_order(t["exit_order_id"]) if t["exit_order_id"] else None
        if o and o["status"] == "filled" and o.get("filled_avg_price"):
            manage.finalize_exit(t["id"], o)
        elif o is None or o["status"] in ("canceled", "expired", "rejected"):
            if t["ticker"] in by_sym:
                db.execute("UPDATE trades SET status = 'open', exit_reason = NULL, exit_order_id = NULL WHERE id = ?", (t["id"],))
                db.log_event("reconcile", f"exit for {t['ticker']} did not fill, trade reopened", "warn")

    # 3. open trades vs broker positions
    for t in db.query("SELECT * FROM trades WHERE status IN ('open','closing')"):
        pos = by_sym.get(t["ticker"])
        if pos is None:
            if t["status"] == "closing":
                continue
            sells = []
            try:
                sells = [s for s in broker.recent_sells(t["ticker"], t["ts_open"]) if s["status"] == "filled"]
            except Exception:
                pass
            if sells and sells[0].get("filled_avg_price"):
                _discrepancy("closed_outside_app", f"{t['ticker']} trade {t['id']} no longer held at broker")
                manage.finalize_exit(t["id"], sells[0], reason="closed_at_broker")
            else:
                _discrepancy("position_missing", f"{t['ticker']} trade {t['id']} not held at broker, no sell found")
        elif abs(pos["qty"] - t["qty"]) > max(1e-6, 0.005 * t["qty"]):
            _discrepancy("qty_mismatch", f"{t['ticker']} ours {t['qty']:.4f} broker {pos['qty']:.4f}")
            db.execute("UPDATE trades SET qty = ? WHERE id = ?", (pos["qty"], t["id"]))

    # 4. positions at the broker we know nothing about
    ours = {r["ticker"] for r in db.query("SELECT ticker FROM trades WHERE status IN ('open','closing')")}
    pend = {r["ticker"] for r in db.query("SELECT ticker FROM pending_orders")}
    for sym in by_sym:
        if sym not in ours and sym not in pend:
            _discrepancy("untracked_position", f"{sym} held at broker, no matching trade in our tables")

    # 5. snapshot for the dashboard
    db.execute("DELETE FROM positions_snapshot")
    now = timeutil.iso()
    for p in positions:
        db.insert("positions_snapshot", {"symbol": p["symbol"], "qty": p["qty"], "avg_entry": p["avg_entry"],
                                         "current_price": p["current_price"], "market_value": p["market_value"],
                                         "unrealized_pl": p["unrealized_pl"], "updated_at": now})
    return positions
