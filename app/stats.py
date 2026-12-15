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
        d["llm_usd"] += r["cost_usd"] or 0.0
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
