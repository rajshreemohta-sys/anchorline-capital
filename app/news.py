"""Ingest news from six sources, dedupe on canonical URL, map each item to an allowlisted ticker or drop it."""
from __future__ import annotations

import html
import re
import time
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests

from . import broker as broker_mod
from . import config, db, timeutil

_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "cmpid", "ref", "guccounter",
             "mod", "taid", "fbclid", "gclid", "src", "ncid", "siteid"}
_UA = "Mozilla/5.0 (compatible; AnchorlineCapital/1.0)"

_edgar_cik_map: dict[int, str] = {}


def _ua(source: str) -> dict:
    if source == "edgar":
        return {"User-Agent": config.env("EDGAR_USER_AGENT", "AnchorlinePilot contact@example.com"),
                "Accept-Encoding": "gzip, deflate"}
    return {"User-Agent": _UA}


def canonical_url(url: str) -> str:
    try:
        p = urlparse(url.strip())
    except Exception:
        return url.strip()
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=False) if k.lower() not in _TRACKING]
    path = p.path.rstrip("/") or "/"
    return urlunparse((p.scheme.lower() or "https", p.netloc.lower(), path, "", urlencode(q), ""))


def _clean(text: str | None, limit: int = 1500) -> str:
    if not text:
        return ""
    t = re.sub(r"<[^>]+>", " ", text)
    t = html.unescape(t)
    return re.sub(r"\s+", " ", t).strip()[:limit]


# --- ticker mapping -----------------------------------------------------------------------------
_EXCHANGE_RE = re.compile(r"\((?:NASDAQ|Nasdaq|NYSE|NYSE American)\s*[:\-]\s*([A-Z\.]{1,5})\)")
_CASHTAG_RE = re.compile(r"\$([A-Z]{1,5})\b")


def map_tickers(text: str, carried: list[str] | None = None) -> list[str]:
    """Use symbols the item carries first; otherwise exchange tags, cashtags, then the keyword table."""
    allow = set(config.ALLOWLIST)
    found: list[str] = []
    for t in carried or []:
        t = t.upper().strip()
        if t in allow and t not in found:
            found.append(t)
    if found:
        return found[:3]
    for rx in (_EXCHANGE_RE, _CASHTAG_RE):
        for m in rx.finditer(text):
            t = m.group(1)
            if t in allow and t not in found:
                found.append(t)
    for rx, t in config.KEYWORD_TABLE:
        if t not in found and rx.search(text):
            found.append(t)
    return found[:4]


# --- fetchers (each returns raw items; failures raise and are caught by the caller) --------------
def _get(url: str, source: str, timeout: int = 20) -> requests.Response:
    r = requests.get(url, headers=_ua(source), timeout=timeout)
    r.raise_for_status()
    return r


def _published(entry) -> str:
    for k in ("published_parsed", "updated_parsed"):
        v = entry.get(k)
        if v:
            try:
                from datetime import datetime, timezone

                return datetime(*v[:6], tzinfo=timezone.utc).isoformat(timespec="seconds")
            except Exception:
                pass
    for k in ("published", "updated"):
        v = entry.get(k)
        if v:
            try:
                return timeutil.iso(parsedate_to_datetime(v))
            except Exception:
                pass
    return timeutil.iso()


def fetch_rss(source: str) -> list[dict]:
    import feedparser

    items = []
    ok_any = False
    last_err = None
    for url in config.RSS_FEEDS[source]:
        try:
            r = _get(url, source)
            feed = feedparser.parse(r.content)
            ok_any = True
            for e in feed.entries[:80]:
                link = e.get("link")
                title = _clean(e.get("title"), 300)
                if not link or not title:
                    continue
                items.append({"source": source, "headline": title, "summary": _clean(e.get("summary")),
                              "url": link, "carried": [], "published_at": _published(e)})
        except Exception as ex:
            last_err = ex
    if not ok_any and last_err:
        raise last_err
    return items


def fetch_alpaca() -> list[dict]:
    b = broker_mod.get_broker()
    raw = b.news(config.ALLOWLIST, 50)
    items = []
    for n in raw:
        if not n.get("url") or not n.get("headline"):
            continue
        items.append({"source": "alpaca", "headline": _clean(n["headline"], 300), "summary": _clean(n.get("summary")),
                      "url": n["url"], "carried": n.get("symbols") or [],
                      "published_at": n.get("created_at") or timeutil.iso()})
    return items


def _load_cik_map() -> dict[int, str]:
    global _edgar_cik_map
    if _edgar_cik_map:
        return _edgar_cik_map
    j = _get(config.EDGAR_TICKER_MAP_URL, "edgar").json()
    allow = set(config.ALLOWLIST)
    m = {}
    for row in j.values():
        t = str(row.get("ticker", "")).upper().replace("-", ".")
        if t in allow:
            m[int(row["cik_str"])] = t
    _edgar_cik_map = m
    return m


_ITEM_RE = re.compile(r"Item\s+(\d\.\d{2})[:\s]+([^\n<]{0,90})")


def _edgar_enrich(url: str) -> str:
    """Best effort: fetch the filing index, then the first chunk of the main document."""
    try:
        idx = _get(url, "edgar", timeout=12).text
        m = re.search(r'href="(/Archives/edgar/data/[^"]+?\.htm)"', idx)
        if not m:
            return ""
        time.sleep(0.15)
        doc = _get("https://www.sec.gov" + m.group(1), "edgar", timeout=15).text
        body = _clean(doc, 6000)
        i = body.find("Item ")
        return body[i:i + 1800] if i >= 0 else body[:1800]
    except Exception:
        return ""


def fetch_edgar() -> list[dict]:
    import feedparser

    cikmap = _load_cik_map()
    r = _get(config.EDGAR_CURRENT_URL, "edgar")
    feed = feedparser.parse(r.content)
    items = []
    for e in feed.entries:
        title = e.get("title", "")
        link = e.get("link", "")
        m = re.search(r"\((\d{6,10})\)", title)
        if not m or not link:
            continue
        ticker = cikmap.get(int(m.group(1)))
        if not ticker:
            continue
        summary = _clean(e.get("summary"), 800)
        items.append({"source": "edgar", "headline": f"SEC 8-K filing: {_clean(title, 200)}", "summary": summary,
                      "url": link, "carried": [ticker], "published_at": _published(e), "enrich": True})
    return items


FETCHERS = {
    "edgar": fetch_edgar,
    "alpaca": fetch_alpaca,
    **{s: (lambda s=s: fetch_rss(s)) for s in config.RSS_FEEDS},
}


def _set_status(source: str, ok: bool, count: int, err: str | None) -> None:
    now = timeutil.iso()
    row = db.one("SELECT last_ok FROM feed_status WHERE source = ?", (source,))
    last_ok = now if ok else (row["last_ok"] if row else None)
    db.execute(
        "INSERT INTO feed_status (source, ok, last_ok, last_error, last_count, checked_at) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT (source) DO UPDATE SET ok = excluded.ok, last_ok = excluded.last_ok, "
        "last_error = excluded.last_error, last_count = excluded.last_count, checked_at = excluded.checked_at",
        (source, 1 if ok else 0, last_ok, config.scrub(err)[:300] if err else None, count, now),
    )


def store_items(raw: list[dict]) -> dict:
    stats = {"seen": len(raw), "new": 0, "dup": 0, "no_ticker": 0}
    for it in raw:
        text = f"{it['headline']} {it.get('summary', '')}"
        tickers = map_tickers(text, it.get("carried"))
        if not tickers:
            stats["no_ticker"] += 1  # macro or unmapped story: no ticker, no trade
            continue
        canon = canonical_url(it["url"])
        if db.one("SELECT id FROM news_items WHERE canonical_url = ?", (canon,)):
            stats["dup"] += 1
            continue
        summary = it.get("summary", "")
        if it.get("enrich"):
            extra = _edgar_enrich(it["url"])
            if extra:
                summary = (summary + " | Filing text: " + extra)[:2500]
        new_id = db.insert(
            "news_items",
            {"source": it["source"], "headline": it["headline"], "summary": summary, "url": it["url"],
             "canonical_url": canon, "tickers": db.jdump(tickers), "published_at": it["published_at"],
             "fetched_at": timeutil.iso(), "processed": 0, "status": "new"},
            ignore_conflict=True,
        )
        if new_id:
            stats["new"] += 1
        else:
            stats["dup"] += 1
    return stats


def ingest(sources: list[str] | None = None) -> dict:
    """Run every source. One source failing is logged and skipped, never fatal."""
    total = {"new": 0, "sources": {}}
    for name in sources or list(FETCHERS):
        try:
            raw = FETCHERS[name]()
            st = store_items(raw)
            _set_status(name, True, len(raw), None)
            total["new"] += st["new"]
            total["sources"][name] = st
        except Exception as e:
            _set_status(name, False, 0, str(e))
            total["sources"][name] = {"error": config.scrub(e)[:200]}
            db.log_event("ingest", f"source {name} failed, skipped: {config.scrub(e)[:200]}", "warn")
    db.touch_job("ingest")
    db.log_event("ingest", f"ingest done: {total['new']} new items from {len(total['sources'])} sources")
    return total


def startup_feed_test() -> dict:
    """At startup, test every feed and log which are alive."""
    res = {}
    for name, fn in FETCHERS.items():
        try:
            n = len(fn())
            _set_status(name, True, n, None)
            res[name] = f"alive ({n} items)"
        except Exception as e:
            _set_status(name, False, 0, str(e))
            res[name] = f"DEAD: {config.scrub(e)[:120]}"
    for k, v in res.items():
        db.log_event("startup", f"feed {k}: {v}", "info" if v.startswith("alive") else "warn")
    return res


def candidates(limit: int = 30, max_age_hours: int = 72) -> list[dict]:
    """Unprocessed items from the last few days, best source first, then newest."""
    cutoff = timeutil.minus(max_age_hours * 3600)
    rows = db.query(
        "SELECT n.*, COALESCE(w.weight, 0.5) AS weight FROM news_items n LEFT JOIN weights w ON w.source = n.source "
        "WHERE n.processed = 0 AND COALESCE(n.published_at, n.fetched_at) >= ? "
        "ORDER BY COALESCE(w.weight, 0.5) DESC, n.published_at DESC LIMIT ?",
        (cutoff, limit),
    )
    for r in rows:
        r["tickers"] = db.jload(r["tickers"], [])
    return rows
