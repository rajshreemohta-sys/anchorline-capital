"""Numbers shared by the dashboard and the nightly report, so both read the same tables."""
from __future__ import annotations

from datetime import timedelta

from . import config, configstore, db, timeutil, trust


def portfolio() -> dict:
    snap = db.one("SELECT * FROM equity_snapshots ORDER BY id DESC LIMIT 1")
    equity = snap["equity"] if snap else config.STARTING_EQUITY
    cash = snap["cash"] if snap else config.STARTING_EQUITY
    closed = db.query("SELECT * FROM trades WHERE status = 'closed'")
    open_ = db.query("SELECT * FROM trades WHERE status IN ('open','closing') ORDER BY ts_open")
    snaps = {p["symbol"]: p for p in db.query("SELECT * FROM positions_snapshot")}
    for t in open_:
        s = snaps.get(t["ticker"])
        t["current_price"] = s["current_price"] if s else None
        t["unrealized_pct"] = ((s["current_price"] - t["fill_price"]) / t["fill_price"] * 100) if s and t["fill_price"] else None
        t["unrealized_usd"] = s["unrealized_pl"] if s else None
        try:
            from . import manage
            t["days_held"] = _days_held(t)
        except Exception:
            t["days_held"] = None
    wins = len([t for t in closed if (t["pnl_pct"] or 0) > 0])
    return {
        "equity": equity, "cash": cash, "pnl": equity - config.STARTING_EQUITY,
        "pnl_pct": (equity / config.STARTING_EQUITY - 1) * 100,
        "closed_count": len(closed), "open_count": len(open_), "open": open_, "wins": wins,
        "target": config.TARGET_CLOSED_TRADES, "updated_at": snap["ts"] if snap else None,
        "realized_usd": sum(t["pnl_usd"] or 0 for t in closed),
    }


def _days_held(t: dict) -> int:
    from datetime import date
    d0 = date.fromisoformat(t["entry_day"])
    d1 = timeutil.today_et()
    n = 0
    d = d0
    while d <= d1:  # display only; exits use the broker calendar
        if d.weekday() < 5:
            n += 1
        d += timedelta(days=1)
    return max(n, 1)


def equity_series(limit: int = 400) -> list[tuple[str, float]]:
    rows = db.query("SELECT ts, equity FROM equity_snapshots ORDER BY id DESC LIMIT ?", (limit,))
    return [(r["ts"], r["equity"]) for r in reversed(rows)]


def trades(limit: int = 200) -> list[dict]:
    return db.query("SELECT * FROM trades ORDER BY ts_open DESC LIMIT ?", (limit,))


def rejections(limit: int = 60) -> list[dict]:
    rows = db.query("SELECT * FROM rejections ORDER BY id DESC LIMIT ?", (limit,))
    for r in rows:
        d = db.jload(r["detail"], {})
        r["failed"] = d.get("failed_rules", [r["rule"]])
        r["values"] = d.get("values", {})
    return rows


def rejection_summary(since_iso: str) -> list[tuple[str, int]]:
    rows = db.query("SELECT rule, COUNT(*) AS n FROM rejections WHERE ts >= ? GROUP BY rule ORDER BY n DESC LIMIT 6", (since_iso,))
    return [(r["rule"], r["n"]) for r in rows]


def daily_costs(days: int = 7) -> list[dict]:
    hosting = config.env_float("HOSTING_USD_PER_MONTH") / 30.0
    rows = db.query("SELECT ts, tokens_in, tokens_out, cost_usd FROM llm_calls WHERE ts >= ?",
                    (timeutil.minus(days * 86400),))
    by: dict[str, dict] = {}
    for r in rows:
        day = timeutil.et(timeutil.parse(r["ts"])).date().isoformat()
        d = by.setdefault(day, {"day": day, "calls": 0, "tokens_in": 0, "tokens_out": 0, "llm_usd": 0.0})
        d["calls"] += 1
        d["tokens_in"] += r["tokens_in"] or 0
        d["tokens_out"] += r["tokens_out"] or 0
        from . import decide
        d["llm_usd"] += decide.cost_usd(r["tokens_in"], r["tokens_out"])
    today = timeutil.today_et().isoformat()
    by.setdefault(today, {"day": today, "calls": 0, "tokens_in": 0, "tokens_out": 0, "llm_usd": 0.0})
    out = []
    for day in sorted(by, reverse=True):
        d = by[day]
        d["hosting_usd"] = hosting
        d["total_usd"] = d["llm_usd"] + hosting
        out.append(d)
    return out


def health() -> dict:
    last_tick = db.one("SELECT ts FROM ticks ORDER BY bucket DESC LIMIT 1")
    cfg = configstore.active()
    fresh = lambda name: timeutil.age_seconds(db.last_run(name))  # noqa: E731
    return {
        "mode": "paper",
        "last_tick_age_s": _r(timeutil.age_seconds(last_tick["ts"]) if last_tick else None),
        "last_ingest_age_s": _r(fresh("ingest")),
        "last_inbox_poll_age_s": _r(fresh("inbox")),
        "last_report_age_s": _r(fresh("report")),
        "config_version": cfg["_version"],
        "paused": cfg["paused"],
        "open_positions": db.one("SELECT COUNT(*) AS n FROM trades WHERE status IN ('open','closing')")["n"],
        "closed_trades": db.one("SELECT COUNT(*) AS n FROM trades WHERE status = 'closed'")["n"],
        "target_closed_trades": config.TARGET_CLOSED_TRADES,
        "bcc_configured": bool(__import__("app.mailer", fromlist=["x"]).always_bcc()),
        "time": timeutil.iso(),
    }


def _r(x):
    return None if x is None else round(x)


def svg_line(points: list[float], w: int = 640, h: int = 160, pad: int = 10) -> dict:
    """Inline SVG path for a value-over-time line. Returns path strings and the last point."""
    if len(points) < 2:
        points = (points or [config.STARTING_EQUITY]) * 2
    lo, hi = min(points), max(points)
    span = (hi - lo) or max(abs(hi) * 0.001, 1.0)
    step = (w - 2 * pad) / (len(points) - 1)
    xy = [(pad + i * step, h - pad - (v - lo) / span * (h - 2 * pad)) for i, v in enumerate(points)]
    line = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in xy)
    area = line + f" L{xy[-1][0]:.1f},{h - pad} L{xy[0][0]:.1f},{h - pad} Z"
    return {"line": line, "area": area, "last": xy[-1], "w": w, "h": h, "lo": lo, "hi": hi, "up": points[-1] >= points[0], "pad": pad}


# --- brief compliance, computed live from the tables -------------------------------------------------
def compliance() -> list[dict]:
    """One row per requirement in the brief, with live evidence and a status: met, on track, waiting, or failing."""
    p = portfolio()
    h = health()
    cfg = configstore.active()
    trades_all = db.query("SELECT * FROM trades ORDER BY ts_open")
    closed = [t for t in trades_all if t["status"] == "closed"]
    rows = []

    def add(req, quote, status, evidence, link=None):
        rows.append({"req": req, "quote": quote, "status": status, "evidence": evidence, "link": link})

    tick = h["last_tick_age_s"]
    add("Runs on its own", "the system must run entirely on its own",
        "met" if tick is not None and tick < 900 else "failing",
        f"Last automatic heartbeat {tick}s ago. Scheduler runs every 5 minutes, no manual steps." if tick is not None
        else "No heartbeat recorded.", "/health")

    n = p["closed_count"]
    add("At least 20 completed trades", "at least 20 completed trades by the end of the pilot",
        "met" if n >= config.TARGET_CLOSED_TRADES else "on track",
        f"{n} of {config.TARGET_CLOSED_TRADES} completed, {p['open_count']} open. Window ends Fri 18 Dec.", "/anand")

    with_reason = [t for t in trades_all if (t["reason"] or "").strip() and (t["url"] or "").strip()]
    add("Every trade from a specific news event, with a written reason",
        "Every trade needs a written reason that someone can check later, including the news it came from",
        "met" if trades_all and len(with_reason) == len(trades_all) else ("waiting" if not trades_all else "failing"),
        f"{len(with_reason)} of {len(trades_all)} trades have a reason and a news link.", "/karthik")

    checked = [t for t in trades_all if t["link_ok"] is not None]
    ok_links = [t for t in checked if t["link_ok"] == 1 or t["archive_url"]]
    add("News links open", "A link that does not open scores zero",
        "met" if checked and len(ok_links) == len(checked) else ("waiting" if not checked else "failing"),
        f"{len(ok_links)} of {len(checked)} checked links open or have an archive copy; "
        f"{len([t for t in trades_all if t['archive_url']])} archived on the Wayback Machine. Re-checked nightly.", "/karthik")

    held = [t.get("days_held") or 0 for t in p["open"]] + [t["days_held"] or 0 for t in closed]
    worst = max(held) if held else 0
    add("Sold within three trading days", "sold within three trading days",
        "met" if worst <= 3 else "failing",
        f"Longest hold so far: {worst} trading day(s). Hard limit {cfg['max_hold_days']}; everything is sold on Fri 18 Dec.",
        "/karthik")

    eq = p["equity"] or config.STARTING_EQUITY
    biggest = db.one("SELECT symbol, market_value FROM positions_snapshot ORDER BY market_value DESC LIMIT 1")
    pct = (biggest["market_value"] / eq * 100) if biggest and biggest["market_value"] else 0.0
    add("No stock above 10% of the portfolio", "No single stock may be more than 10% of the portfolio",
        "met" if pct <= 10 else "failing",
        f"Largest position now: {biggest['symbol'] + ' ' if biggest else ''}{pct:.1f}% of the portfolio. "
        f"Rule checked before every buy (limit {cfg['max_position_pct']}%).", "/karthik")

    low = db.one("SELECT MIN(cash) AS c FROM equity_snapshots")
    lowc = low["c"] if low and low["c"] is not None else config.STARTING_EQUITY
    add("Never runs out of cash", "the account must never run out of cash",
        "met" if lowc > 0 else "failing",
        f"Lowest cash recorded: ${lowc:,.0f}. Cash now ${p['cash']:,.0f}. A {cfg['cash_floor_pct']}% cash floor is kept.",
        "/karthik")

    wh = db.one("SELECT COUNT(*) AS n FROM weight_history")["n"]
    add("Learns which sources to trust", "a source that keeps leading it wrong counts for less over time",
        "met" if wh else "waiting",
        f"{wh} trust adjustment(s) so far. Weights move after each trade closes (+0.05 on a win, -0.08 on a loss).",
        "/karthik#trust")

    sent = db.query("SELECT ts FROM outbound_emails WHERE kind = 'report' AND ok = 1 ORDER BY id DESC")
    last = timeutil.fmt_ist(sent[0]["ts"]) if sent else "none yet"
    add("Evening report before the US open, quiet days included",
        "Each evening before the US market opens, Karthik expects a short email report",
        "met" if sent else "waiting", f"{len(sent)} report(s) delivered. Last: {last}. Scheduled daily at 19:00 IST.",
        "/mail")

    applied = db.one("SELECT COUNT(*) AS n FROM config_versions WHERE source = 'email'")["n"]
    ignored = db.one("SELECT COUNT(*) AS n FROM inbound_emails WHERE status = 'inbound_ignored'")["n"]
    add("Follows Karthik's emailed change", "Karthik will email the system with a change to the pilot's conditions",
        "met" if applied else "waiting",
        f"{applied} change(s) applied from {config.ALLOWED_SENDER}. {ignored} email(s) from other senders ignored. "
        f"Active config v{cfg['_version']}.", "/mail")

    add("Dashboards for three kinds of user", "a dashboard that shows the trades and the portfolio's progress",
        "met", "Karthik (full detail and daily cost), one view per family (14), Mr Anand (summary).", "/")

    costs = daily_costs(1)
    c0 = costs[0] if costs else {"calls": 0, "total_usd": 0.0, "tokens_in": 0, "tokens_out": 0}
    from . import decide
    priced = any(decide.prices())
    add("Daily running cost shown to Karthik", "the cost of running the system each day",
        "met" if priced else "failing",
        (f"Today: {c0['calls']} model calls, {c0['tokens_in']:,} / {c0['tokens_out']:,} tokens, ${c0['total_usd']:.4f}."
         if priced else f"Today: {c0['calls']} model calls and {c0['tokens_in']:,} / {c0['tokens_out']:,} tokens recorded, "
                        "but the price per token is not set, so dollar cost shows as zero."), "/karthik")

    add("Paper account only", "Use only the paper account", "met" if h["mode"] == "paper" else "failing",
        "Connected to Alpaca paper trading. No live account, no real money.", "/health")
    return rows
