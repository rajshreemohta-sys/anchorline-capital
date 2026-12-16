"""Database layer: Postgres (Neon) in production, SQLite for local runs and tests.

All SQL in the app is written with `?` placeholders and portable types. Times are UTC ISO text.
Connections are per thread, autocommit, and reconnect with retry (Neon free scales to zero).
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from typing import Any, Iterable

from . import config, timeutil

log = logging.getLogger("anchorline")

_local = threading.local()
_url_override: str | None = None


def database_url() -> str:
    return _url_override or config.env("DATABASE_URL") or "sqlite:///anchorline_local.db"


def use_url(url: str) -> None:
    """Tests point the app at a temp SQLite file."""
    global _url_override
    _url_override = url
    close_all()


def is_pg() -> bool:
    return database_url().startswith(("postgres://", "postgresql://"))


def close_all() -> None:
    c = getattr(_local, "conn", None)
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
    _local.conn = None
    _local.url = None


def _connect():
    url = database_url()
    last: Exception | None = None
    for attempt in range(6):
        try:
            if is_pg():
                import psycopg
                from psycopg.rows import dict_row

                return psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=15)
            path = url.replace("sqlite:///", "", 1)
            conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            return conn
        except Exception as e:  # Neon waking up, network blip
            last = e
            time.sleep(min(2 ** attempt, 10))
    raise RuntimeError(f"database unavailable: {config.scrub(last)}")


def conn():
    c = getattr(_local, "conn", None)
    if c is None or getattr(_local, "url", None) != database_url():
        c = _connect()
        _local.conn = c
        _local.url = database_url()
    return c


def _sql(q: str) -> str:
    return q.replace("?", "%s") if is_pg() else q


def _rows(cur) -> list[dict]:
    rows = cur.fetchall()
    return [dict(r) for r in rows]


def _run(q: str, params: Iterable[Any] = (), fetch: str | None = None):
    params = tuple(params)
    for attempt in range(2):
        try:
            c = conn()
            cur = c.cursor()
            cur.execute(_sql(q), params)
            if fetch == "all":
                return _rows(cur)
            if fetch == "one":
                r = cur.fetchone()
                return dict(r) if r is not None else None
            return cur.rowcount
        except (sqlite3.ProgrammingError, sqlite3.IntegrityError, sqlite3.OperationalError) as e:
            if isinstance(e, sqlite3.OperationalError) and "locked" in str(e) and attempt == 0:
                time.sleep(1)
                continue
            raise
        except Exception as e:
            name = type(e).__name__
            if name in ("OperationalError", "InterfaceError", "AdminShutdown", "ConnectionTimeout") and attempt == 0:
                close_all()
                time.sleep(1)
                continue
            raise
    return None


def query(q: str, params: Iterable[Any] = ()) -> list[dict]:
    return _run(q, params, "all") or []


def one(q: str, params: Iterable[Any] = ()) -> dict | None:
    return _run(q, params, "one")


def execute(q: str, params: Iterable[Any] = ()) -> int:
    return _run(q, params) or 0


def insert(table: str, row: dict, ignore_conflict: bool = False) -> int | None:
    """Insert a row. Returns the new id (or None if ignored / table has no id)."""
    cols = list(row)
    q = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})"
    if ignore_conflict:
        q += " ON CONFLICT DO NOTHING"
    vals = [row[c] for c in cols]
    has_id = table in _ID_TABLES
    if is_pg():
        if has_id:
            r = one(q + " RETURNING id", vals) if not ignore_conflict else one(q + " RETURNING id", vals)
            return r["id"] if r else None
        n = execute(q, vals)
        return 1 if n else None
    c = conn()
    cur = c.cursor()
    cur.execute(q, vals)
    if cur.rowcount == 0:
        return None
    return cur.lastrowid if has_id else 1


def update(table: str, where_col: str, where_val: Any, row: dict) -> int:
    cols = list(row)
    q = f"UPDATE {table} SET {', '.join(c + ' = ?' for c in cols)} WHERE {where_col} = ?"
    return execute(q, [row[c] for c in cols] + [where_val])


# --- schema ---------------------------------------------------------------------------------
_ID_TABLES = {
    "events", "news_items", "llm_calls", "decisions", "rejections", "weight_history", "inbound_emails",
    "outbound_emails", "equity_snapshots", "link_checks", "discrepancies",
}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ticks (bucket TEXT PRIMARY KEY, ts TEXT NOT NULL, source TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS settings (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS events (id {ID}, ts TEXT NOT NULL, level TEXT, area TEXT, msg TEXT);
CREATE TABLE IF NOT EXISTS job_runs (name TEXT PRIMARY KEY, last_run TEXT);
CREATE TABLE IF NOT EXISTS job_keys (name TEXT NOT NULL, k TEXT NOT NULL, ts TEXT, PRIMARY KEY (name, k));
CREATE TABLE IF NOT EXISTS feed_status (source TEXT PRIMARY KEY, ok INTEGER, last_ok TEXT, last_error TEXT,
  last_count INTEGER, checked_at TEXT);
CREATE TABLE IF NOT EXISTS news_items (id {ID}, source TEXT NOT NULL, headline TEXT NOT NULL, summary TEXT,
  url TEXT NOT NULL, canonical_url TEXT NOT NULL UNIQUE, tickers TEXT, published_at TEXT, fetched_at TEXT,
  processed INTEGER DEFAULT 0, status TEXT);
CREATE TABLE IF NOT EXISTS llm_calls (id {ID}, ts TEXT, purpose TEXT, model TEXT, prompt TEXT, reply TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd DOUBLE PRECISION, ok INTEGER, error TEXT, news_id BIGINT);
CREATE TABLE IF NOT EXISTS decisions (id {ID}, ts TEXT, news_id BIGINT, ticker TEXT, confidence DOUBLE PRECISION,
  thesis TEXT, news_url TEXT, valid INTEGER, problem TEXT, via TEXT, preview INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS rejections (id {ID}, ts TEXT, ticker TEXT, rule TEXT, detail TEXT, news_id BIGINT,
  config_version INTEGER);
CREATE TABLE IF NOT EXISTS pending_orders (client_order_id TEXT PRIMARY KEY, ts TEXT, ticker TEXT, news_id BIGINT,
  notional DOUBLE PRECISION, context TEXT, day TEXT);
CREATE TABLE IF NOT EXISTS trades (id TEXT PRIMARY KEY, ts_open TEXT, ticker TEXT, side TEXT, qty DOUBLE PRECISION,
  fill_price DOUBLE PRECISION, notional DOUBLE PRECISION, source TEXT, headline TEXT, url TEXT, url_status INTEGER,
  link_ok INTEGER, archive_url TEXT, reason TEXT, confidence DOUBLE PRECISION, config_version INTEGER,
  entry_order_id TEXT, entry_day TEXT, news_id BIGINT, status TEXT, exit_ts TEXT, exit_price DOUBLE PRECISION,
  exit_reason TEXT, exit_order_id TEXT, pnl_usd DOUBLE PRECISION, pnl_pct DOUBLE PRECISION, days_held INTEGER);
CREATE TABLE IF NOT EXISTS weights (source TEXT PRIMARY KEY, weight DOUBLE PRECISION, updated_at TEXT);
CREATE TABLE IF NOT EXISTS weight_history (id {ID}, ts TEXT, source TEXT, old_weight DOUBLE PRECISION,
  new_weight DOUBLE PRECISION, trade_id TEXT, pnl_pct DOUBLE PRECISION, note TEXT);
CREATE TABLE IF NOT EXISTS config_versions (version INTEGER PRIMARY KEY, json TEXT NOT NULL, sha256 TEXT,
  message_id TEXT, applied_at TEXT, source TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS inbound_emails (id {ID}, ts TEXT, message_id TEXT UNIQUE, sender TEXT, subject TEXT,
  body TEXT, status TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS outbound_emails (id {ID}, ts TEXT, to_addr TEXT, subject TEXT, body TEXT, kind TEXT,
  ok INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS equity_snapshots (id {ID}, ts TEXT, equity DOUBLE PRECISION, cash DOUBLE PRECISION);
CREATE TABLE IF NOT EXISTS positions_snapshot (symbol TEXT PRIMARY KEY, qty DOUBLE PRECISION,
  avg_entry DOUBLE PRECISION, current_price DOUBLE PRECISION, market_value DOUBLE PRECISION,
  unrealized_pl DOUBLE PRECISION, updated_at TEXT);
CREATE TABLE IF NOT EXISTS link_checks (id {ID}, ts TEXT, trade_id TEXT, url TEXT, status INTEGER, ok INTEGER,
  note TEXT);
CREATE TABLE IF NOT EXISTS discrepancies (id {ID}, ts TEXT, kind TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS idx_news_proc ON news_items (processed, published_at);
CREATE INDEX IF NOT EXISTS idx_trades_status ON trades (status);
CREATE INDEX IF NOT EXISTS idx_rej_ts ON rejections (ts);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events (ts);
"""


def init_schema() -> None:
    idcol = "BIGSERIAL PRIMARY KEY" if is_pg() else "INTEGER PRIMARY KEY AUTOINCREMENT"
    ddl = _SCHEMA.replace("{ID}", idcol)
    for stmt in [s.strip() for s in ddl.split(";") if s.strip()]:
        execute(stmt)


# --- logging to the events table --------------------------------------------------------------
def log_event(area: str, msg: str, level: str = "info") -> None:
    msg = config.scrub(msg)
    getattr(log, "warning" if level == "warn" else level, log.info)("[%s] %s", area, msg)
    try:
        insert("events", {"ts": timeutil.iso(), "level": level, "area": area, "msg": msg[:2000]})
    except Exception as e:  # logging must never break the loop
        log.error("could not write event: %s", config.scrub(e))


def jdump(o: Any) -> str:
    return json.dumps(o, default=str, sort_keys=True)


def jload(s: str | None, default: Any = None) -> Any:
    if not s:
        return default
    try:
        return json.loads(s)
    except Exception:
        return default


# --- job claiming (so APScheduler and /tick never run the same work twice) ----------------------
def claim_interval(name: str, min_seconds: float) -> bool:
    now = timeutil.iso()
    cutoff = timeutil.minus(min_seconds)
    n = execute(
        "INSERT INTO job_runs (name, last_run) VALUES (?, ?) ON CONFLICT (name) DO UPDATE "
        "SET last_run = excluded.last_run WHERE job_runs.last_run <= ?",
        (name, now, cutoff),
    )
    return n > 0


def claim_key(name: str, key: str) -> bool:
    return execute(
        "INSERT INTO job_keys (name, k, ts) VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (name, key, timeutil.iso())
    ) > 0


def release_key(name: str, key: str) -> None:
    execute("DELETE FROM job_keys WHERE name = ? AND k = ?", (name, key))


def last_run(name: str) -> str | None:
    r = one("SELECT last_run FROM job_runs WHERE name = ?", (name,))
    return r["last_run"] if r else None


def touch_job(name: str) -> None:
    execute(
        "INSERT INTO job_runs (name, last_run) VALUES (?, ?) ON CONFLICT (name) DO UPDATE SET last_run = excluded.last_run",
        (name, timeutil.iso()),
    )
