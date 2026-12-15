"""Source trust. A closed trade moves the weight of the source that led us into it."""
from __future__ import annotations

from . import config, db, timeutil

GOOD, BAD = 1.0, -1.0       # pnl % thresholds
UP, DOWN = 0.05, 0.08
LO, HI = 0.10, 1.00


def seed() -> None:
    for s, meta in config.SOURCES.items():
        db.insert("weights", {"source": s, "weight": meta["weight"], "updated_at": timeutil.iso()}, ignore_conflict=True)


def weight(source: str) -> float:
    r = db.one("SELECT weight FROM weights WHERE source = ?", (source,))
    return r["weight"] if r else config.SOURCES.get(source, {}).get("weight", 0.5)


def all_weights() -> list[dict]:
    return db.query("SELECT * FROM weights ORDER BY weight DESC")


def history(limit: int = 50) -> list[dict]:
    return db.query("SELECT * FROM weight_history ORDER BY id DESC LIMIT ?", (limit,))


def on_close(source: str, pnl_pct: float, trade_id: str) -> float | None:
    if pnl_pct > GOOD:
        delta, note = UP, f"closed {pnl_pct:+.2f}% (better than +1%)"
    elif pnl_pct < BAD:
        delta, note = -DOWN, f"closed {pnl_pct:+.2f}% (worse than -1%)"
    else:
        return None
    old = weight(source)
    new = round(min(HI, max(LO, old + delta)), 4)
    if new == old:
        return None
    db.execute("UPDATE weights SET weight = ?, updated_at = ? WHERE source = ?", (new, timeutil.iso(), source))
    db.insert("weight_history", {"ts": timeutil.iso(), "source": source, "old_weight": old, "new_weight": new,
                                 "trade_id": trade_id, "pnl_pct": pnl_pct, "note": note})
    db.log_event("trust", f"source {source} weight {old:.2f} -> {new:.2f} ({note}) trade {trade_id}")
    return new
