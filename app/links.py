"""Link safety: a news link that does not open scores zero, so we check it, archive it, and re-check nightly."""
from __future__ import annotations

import threading
from urllib.parse import quote

import requests

from . import config, db, timeutil

_BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/124.0 Safari/537.36")
# Publishers often block scripts. These codes mean "the page exists but refuses a bot": treat as open.
_BLOCKED_OK = {401, 403, 405, 406, 429}
DEAD = {404, 410}


def check_url(url: str) -> tuple[int | None, bool, str]:
    """Returns (status, ok, note). ok=False only when the page is clearly gone."""
    headers = {"User-Agent": _BROWSER_UA, "Accept": "text/html,*/*"}
    if "sec.gov" in url:
        headers["User-Agent"] = config.env("EDGAR_USER_AGENT", "AnchorlinePilot contact@example.com")
    try:
        r = requests.get(url, headers=headers, timeout=12, allow_redirects=True, stream=True)
        status = r.status_code
        r.close()
    except requests.exceptions.SSLError:
        return None, False, "ssl error"
    except requests.exceptions.ConnectionError as e:
        txt = str(e)
        if "Name or service not known" in txt or "nodename nor servname" in txt or "NameResolution" in txt:
            return None, False, "dns failure"
        return None, True, "unreachable from here, unverified"
    except requests.RequestException:
        return None, True, "timeout, unverified"
    if status in DEAD:
        return status, False, f"HTTP {status}"
    if status < 400:
        return status, True, "ok"
    if status in _BLOCKED_OK:
        return status, True, f"HTTP {status} (publisher blocks scripts, treated as open)"
    if status >= 500:
        return status, True, f"HTTP {status} (server error, unverified)"
    return status, False, f"HTTP {status}"


def is_permanent_record(url: str) -> bool:
    """SEC EDGAR filings are permanent public records, and the Wayback Machine cannot capture them."""
    return "sec.gov/" in (url or "")


def snapshot_ok(arch: str | None) -> bool | None:
    """True if the archive copy opens, False if the Wayback Machine says it does not exist, None if unknown."""
    if not arch:
        return False
    try:
        r = requests.get(arch, headers={"User-Agent": _BROWSER_UA}, timeout=60, allow_redirects=True, stream=True)
        code = r.status_code
        r.close()
    except requests.RequestException:
        return None
    if code == 200:
        return True
    if code in (404, 410):
        return False
    return None


def archive(url: str) -> str | None:
    """Ask the Wayback Machine to save the page, and return a snapshot link only once we have seen it open."""
    if is_permanent_record(url):
        return None
    cands = []
    try:
        r = requests.get("https://web.archive.org/save/" + url, headers={"User-Agent": _BROWSER_UA}, timeout=60,
                         allow_redirects=True)
        loc = r.headers.get("Content-Location") or ""
        if loc.startswith("/web/"):
            cands.append("https://web.archive.org" + loc)
        if "/web/" in r.url and r.status_code == 200:
            cands.append(r.url)
    except requests.RequestException:
        pass
    try:  # either 403/429 on save, or slow: see whether a snapshot already exists
        j = requests.get("https://archive.org/wayback/available", params={"url": url}, timeout=20).json()
        snap = j.get("archived_snapshots", {}).get("closest")
        if snap and snap.get("available"):
            cands.append(snap["url"].replace("http://", "https://", 1))
    except Exception:
        pass
    for c in dict.fromkeys(cands):
        if snapshot_ok(c) is True:
            return c
    return None


def verified_archive(url: str, current: str | None) -> str | None:
    """Keep the stored copy if it still opens (or cannot be checked right now); replace or drop it if it is gone."""
    if current:
        ok = snapshot_ok(current)
        if ok is True or ok is None:
            return current
    return archive(url)


def finalize_trade_links(trade_id: str) -> None:
    """Runs in the background after a trade is logged. Never blocks or cancels a trade."""
    try:
        t = db.one("SELECT url, archive_url FROM trades WHERE id = ?", (trade_id,))
        if not t:
            return
        status, ok, note = check_url(t["url"])
        arch = verified_archive(t["url"], t["archive_url"])
        db.update("trades", "id", trade_id, {"url_status": status, "link_ok": 1 if ok else 0, "archive_url": arch})
        db.insert("link_checks", {"ts": timeutil.iso(), "trade_id": trade_id, "url": t["url"], "status": status,
                                  "ok": 1 if ok else 0, "note": note + (" | archived" if arch else " | not archived yet")})
    except Exception as e:
        db.log_event("links", f"link finalize failed for {trade_id}: {config.scrub(e)[:150]}", "warn")


def finalize_async(trade_id: str) -> None:
    threading.Thread(target=finalize_trade_links, args=(trade_id,), daemon=True).start()


def nightly_recheck() -> dict:
    """Re-check every trade's link. If the original is dead, the archive copy is the link we show first."""
    rows = db.query("SELECT id, url, archive_url, link_ok FROM trades ORDER BY ts_open DESC LIMIT 300")
    dead = fixed = 0
    for t in rows:
        status, ok, note = check_url(t["url"])
        arch = verified_archive(t["url"], t["archive_url"])
        if not ok:
            dead += 1
            db.log_event("links", f"link dead for trade {t['id']}: {note}; archive={'yes' if arch else 'NO'}", "warn")
        if arch and not t["archive_url"]:
            fixed += 1
        db.update("trades", "id", t["id"], {"url_status": status, "link_ok": 1 if ok else 0, "archive_url": arch})
        db.insert("link_checks", {"ts": timeutil.iso(), "trade_id": t["id"], "url": t["url"], "status": status,
                                  "ok": 1 if ok else 0, "note": note})
    db.touch_job("link_recheck")
    db.log_event("links", f"nightly link re-check: {len(rows)} trades, {dead} dead, {fixed} newly archived")
    return {"checked": len(rows), "dead": dead, "archived_now": fixed}


def preflight(url: str) -> tuple[bool, str]:
    """Before an order: do not trade on a link that is clearly dead."""
    status, ok, note = check_url(url)
    return ok, note
