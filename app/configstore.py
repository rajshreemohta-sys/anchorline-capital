"""Versioned runtime config. The gate reads the latest row on every call."""
from __future__ import annotations

import hashlib
import json

from . import config, db, timeutil


def _row_to_cfg(row: dict) -> dict:
    cfg = dict(config.DEFAULT_CONFIG)
    cfg.update(json.loads(row["json"]))
    cfg["_version"] = row["version"]
    cfg["_applied_at"] = row["applied_at"]
    cfg["_source"] = row["source"]
    cfg["_message_id"] = row["message_id"]
    return cfg


def seed() -> None:
    if db.one("SELECT version FROM config_versions LIMIT 1") is None:
        body = json.dumps(config.DEFAULT_CONFIG, sort_keys=True)
        db.insert(
            "config_versions",
            {"version": 1, "json": body, "sha256": hashlib.sha256(body.encode()).hexdigest(), "message_id": None,
             "applied_at": timeutil.iso(), "source": "defaults", "summary": "defaults"},
            ignore_conflict=True,
        )


def active() -> dict:
    row = db.one("SELECT * FROM config_versions ORDER BY version DESC LIMIT 1")
    if row is None:
        seed()
        row = db.one("SELECT * FROM config_versions ORDER BY version DESC LIMIT 1")
    return _row_to_cfg(row)


def new_version(changes: dict, message_id: str | None, source: str, summary: str) -> dict:
    cur = active()
    merged = {k: cur[k] for k in config.DEFAULT_CONFIG}
    merged.update(changes)
    body = json.dumps(merged, sort_keys=True)
    ver = cur["_version"] + 1
    db.insert(
        "config_versions",
        {"version": ver, "json": body, "sha256": hashlib.sha256(body.encode()).hexdigest(),
         "message_id": message_id, "applied_at": timeutil.iso(), "source": source, "summary": summary},
    )
    return active()


def banner(cfg: dict | None = None) -> str:
    cfg = cfg or active()
    v = cfg["_version"]
    if cfg["_source"] == "email":
        when = timeutil.fmt_ist(cfg["_applied_at"])
        text = f"Active config v{v}, changed {when} by email."
    elif cfg["_source"] == "operator":
        when = timeutil.fmt_ist(cfg["_applied_at"])
        text = f"Active config v{v}, set by the team {when}."
    else:
        text = f"Active config v{v} (defaults)."
    extra = []
    if cfg["paused"]:
        extra.append("TRADING PAUSED")
    return text + ("  " + " ".join(extra) if extra else "")
