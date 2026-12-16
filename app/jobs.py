"""The loop. `tick()` is idempotent per 5-minute bucket, so cron-job.org and APScheduler can both call it.

Every step is wrapped: a failure logs one line and the loop carries on. Nothing here may crash the process.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import timedelta

from . import broker as broker_mod
from . import config, configstore, db, gate, links, mail_in, manage, news, report, timeutil, trade, trust

_body_lock = threading.Lock()
MAX_LLM_PER_TICK = 6
LLM_SPACING_S = 5.0


def safe(name: str, fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except SystemExit:
        raise
    except Exception as e:
        db.log_event("loop", f"step '{name}' failed, continuing: {type(e).__name__}: {config.scrub(e)[:200]}", "error")
        return None


# --- tick ---------------------------------------------------------------------------------------------
def claim_tick(source: str) -> str | None:
    bucket = timeutil.bucket_5min()
    ok = db.insert("ticks", {"bucket": bucket, "ts": timeutil.iso(), "source": source, "detail": None},
                   ignore_conflict=True)
    return bucket if ok else None


def tick(source: str = "sched") -> dict:
    bucket = claim_tick(source)
    if bucket is None:
        return {"status": "skipped", "reason": "bucket already handled"}
    return {"status": "ran", "bucket": bucket, "detail": run_tick_body(bucket)}


def tick_async(source: str) -> dict:
    """For /tick: claim the bucket now, do the work in the background so the cron caller never times out."""
    bucket = claim_tick(source)
    if bucket is None:
        return {"status": "skipped", "reason": "bucket already handled"}
    threading.Thread(target=run_tick_body, args=(bucket,), daemon=True).start()
    return {"status": "accepted", "bucket": bucket}


def run_tick_body(bucket: str | None = None) -> dict:
    if not _body_lock.acquire(blocking=False):
        return {"skipped": "previous tick still running"}
    detail: dict = {}
    try:
        b = safe("broker", broker_mod.get_broker)
        ctx = None
        if b is None:
            db.log_event("loop", "no trade, data unavailable (broker could not be created, check Alpaca keys)", "error")
        else:
            positions = safe("reconcile", trade.reconcile, b)
            detail["reconcile"] = "ok" if positions is not None else "failed"
            safe("equity_snapshot", snapshot_equity, b)
            cfg = configstore.active()
            ctx = safe("context", gate.gather_context, b)
            if ctx and ctx["is_open"]:
                exits = safe("exits", manage.manage_exits, cfg, ctx, b) or []
                detail["exits"] = len(exits)
            elif ctx is None:
                db.log_event("loop", "no trade, data unavailable (broker context failed)", "warn")

        detail["inbox"] = safe("inbox", job_inbox)
        detail["ingest"] = safe("ingest", job_ingest)
        safe("report_catchup", job_report_catchup)
        safe("link_recheck_catchup", job_link_recheck_catchup)

        if b is not None and ctx and ctx["is_open"]:
            detail["decide"] = safe("decide_and_trade", decide_and_trade, b)
        db.log_event("loop", f"tick done {json.dumps(detail, default=str)[:300]}")
    finally:
        if bucket:
            try:
                db.update("ticks", "bucket", bucket, {"detail": db.jdump(detail)[:1500]})
            except Exception:
                pass
        _body_lock.release()
    return detail


def snapshot_equity(b) -> None:
    a = b.account()
    last = db.one("SELECT * FROM equity_snapshots ORDER BY id DESC LIMIT 1")
    if last and abs(last["equity"] - a["equity"]) < 0.005 and (timeutil.age_seconds(last["ts"]) or 0) < 1500:
        return
    db.insert("equity_snapshots", {"ts": timeutil.iso(), "equity": a["equity"], "cash": a["cash"]})


# --- decide + gate + order ---------------------------------------------------------------------------
def _log_rej_once(c: dict, fails: list[dict], cfg: dict, hours: float = 6) -> None:
    exists = db.one("SELECT id FROM rejections WHERE ticker = ? AND rule = ? AND news_id IS ? AND ts >= ?",
                    (c["ticker"], fails[0]["rule"], c.get("news_id"), timeutil.minus(hours * 3600))) \
        if not db.is_pg() else \
        db.one("SELECT id FROM rejections WHERE ticker = ? AND rule = ? AND news_id IS NOT DISTINCT FROM ? AND ts >= ?",
               (c["ticker"], fails[0]["rule"], c.get("news_id"), timeutil.minus(hours * 3600)))
    if not exists:
        gate.log_rejection(c, fails, cfg)


def _mark(news_id: int, status: str, processed: int = 1) -> None:
    db.execute("UPDATE news_items SET processed = ?, status = ? WHERE id = ?", (processed, status, news_id))


GLOBAL_RULES = ("paused", "market_closed", "first_minutes_after_open", "too_close_to_close", "daily_trade_cap",
                "max_open_positions", "cash_floor", "outside_pilot_window")


def global_blockers(ctx: dict, cfg: dict, broker) -> list[dict]:
    """Rules that stop every candidate at once (paused, cap reached, no cash room, market closed)."""
    probe = {"ticker": "*", "source_weight": 1.0, "news_id": None}
    return [f for f in gate.evaluate(probe, ctx, cfg, broker) if f["rule"] in GLOBAL_RULES]


def decide_and_trade(broker=None) -> dict:
    from . import decide

    broker = broker or broker_mod.get_broker()
    out = {"considered": 0, "llm_calls": 0, "orders": 0, "rejected": 0}
    ctx = gate.gather_context(broker)
    cfg = configstore.active()
    g = global_blockers(ctx, cfg, broker)
    if g:
        _log_rej_once({"ticker": "*", "news_id": None, "source": None}, g, cfg, hours=1)
        out["blocked"] = [f["rule"] for f in g]
        return out

    for item in news.candidates(30, max_age_hours=config.NEWS_MAX_AGE_HOURS):
        if out["llm_calls"] >= MAX_LLM_PER_TICK:
            break
        cfg = configstore.active()
        w = item["weight"]
        out["considered"] += 1
        viable, permanent, temporary = [], None, []
        for t in item["tickers"]:
            c = {"ticker": t, "source_weight": w, "news_id": item["id"], "source": item["source"]}
            fails = gate.evaluate(c, ctx, cfg, broker)
            if not fails:
                viable.append(t)
                continue
            perm = [f for f in fails if f["rule"] not in gate.TEMPORARY_RULES]
            if perm:
                permanent = permanent or (c, perm)
            else:
                temporary.append((c, fails))
        if not viable:
            if permanent:
                _log_rej_once(permanent[0], permanent[1], cfg)
                _mark(item["id"], "rejected:" + permanent[1][0]["rule"])
            elif temporary:
                _log_rej_once(temporary[0][0], temporary[0][1], cfg)
            out["rejected"] += 1
            continue

        view = dict(item, tickers=viable)
        react = {}
        for t in viable:
            before = broker.price_at(t, item.get("published_at") or timeutil.iso())
            now_px = broker.last_price(t)
            if before and now_px:
                react[t] = {"before": before, "now": now_px, "move_pct": (now_px - before) / before * 100}
        if not react:
            continue  # no price data yet: no trade on a reaction we cannot see; retried next tick
        view["reaction"] = react
        view["tickers"] = [t for t in viable if t in react]
        d = decide.cached_decision(item["id"])
        if d is not None and d.ticker not in viable:
            d = None
        if d is None:
            if out["llm_calls"] > 0 and config.env("ANCHORLINE_TEST") != "1":
                time.sleep(LLM_SPACING_S)
            d, outcome = decide.decide(view)
            out["llm_calls"] += 1
            if outcome == "llm_unavailable":
                out["llm"] = "unavailable"
                break  # retry next tick
            if outcome == "invalid":
                _mark(item["id"], "llm_invalid")
                continue
        c = {"ticker": d.ticker, "confidence": d.confidence, "source_weight": w, "news_id": item["id"],
             "source": item["source"]}
        mv = react.get(d.ticker, {}).get("move_pct")
        if mv is not None and (mv >= config.PRICED_IN_MOVE_PCT or mv <= config.MARKET_DISAGREES_PCT):
            rule = "already_priced_in" if mv >= config.PRICED_IN_MOVE_PCT else "market_disagrees"
            gate.log_rejection(c, [{"rule": rule, "detail": {"move_since_news_pct": round(mv, 2)}}], configstore.active())
            _mark(item["id"], "rejected:" + rule)
            out["rejected"] += 1
            continue
        ctx = gate.gather_context(broker)
        cfg = configstore.active()
        fails = gate.evaluate(c, ctx, cfg, broker)
        if fails:
            _log_rej_once(c, fails, cfg)
            out["rejected"] += 1
            if all(f["rule"] in gate.TEMPORARY_RULES for f in fails):
                continue  # not now; the cached decision is reused next tick
            _mark(item["id"], "rejected:" + fails[0]["rule"])
            continue
        ok, note = links.preflight(item["url"])
        if not ok:
            gate.log_rejection(c, [{"rule": "news_link_dead", "detail": {"note": note}}], cfg)
            _mark(item["id"], "rejected:news_link_dead")
            out["rejected"] += 1
            continue
        notional = gate.trade_notional(ctx, cfg)
        tid = trade.place_buy(view, d, notional, cfg, broker)
        _mark(item["id"], "ordered" if tid else "order_failed")
        if tid:
            out["orders"] += 1
        ctx = gate.gather_context(broker)
        if global_blockers(ctx, configstore.active(), broker):
            break
    return out


# --- scheduled jobs (each claims its slot, so APScheduler + tick catch-up never double-run) -----------
def job_ingest() -> dict | None:
    if not db.claim_interval("ingest", config.INGEST_SECONDS - 60):
        return None
    return news.ingest()


def job_inbox() -> int | None:
    if not db.claim_interval("inbox", config.INBOX_SECONDS - 45):
        return None
    return mail_in.poll_inbox()


def job_report_catchup() -> bool | None:
    """19:00 IST every day. If the process was asleep at 19:00, the next tick sends it."""
    now = timeutil.ist()
    hh, mm = (configstore.active().get("report_time_ist") or f"{config.REPORT_HOUR_IST}:00").split(":")
    if (now.hour, now.minute) < (int(hh), int(mm)):
        return None
    return report.send_nightly()


def job_report() -> bool | None:
    return job_report_catchup()  # honours an emailed report time


def job_link_recheck_catchup() -> dict | None:
    if not db.claim_interval("link_recheck", 20 * 3600):
        return None
    return links.nightly_recheck()


def job_link_recheck() -> dict:
    return links.nightly_recheck()


def job_open_check() -> None:
    """A dedicated exit check at the open."""
    if not db.claim_interval("open_check", 120):
        return
    b = safe("broker", broker_mod.get_broker)
    if b is None:
        return
    safe("reconcile", trade.reconcile, b)
    ctx = safe("context", gate.gather_context, b)
    if ctx and ctx["is_open"]:
        safe("exits", manage.manage_exits, configstore.active(), ctx, b)
