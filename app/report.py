"""Nightly report: 19:00 IST (about an hour before the US open), every day, even with nothing to say."""
from __future__ import annotations

import html as htmllib
import re

from . import config, configstore, db, decide, mailer, news, stats, timeutil


def _since() -> str:
    r = db.one("SELECT ts FROM outbound_emails WHERE kind = 'report' AND ok = 1 ORDER BY id DESC LIMIT 1")
    return r["ts"] if r else timeutil.minus(36 * 3600)


def _base_url() -> str:
    return config.env("PUBLIC_BASE_URL").rstrip("/")


def _trade_lines(t: dict, closed: bool) -> list[str]:
    out = []
    if closed:
        out.append(f"- SOLD {t['ticker']}: {t['pnl_pct']:+.2f}% ({t['pnl_usd']:+,.2f} USD), exit reason: {t['exit_reason']}, "
                   f"held {t['days_held'] or '?'} trading day(s). Bought {timeutil.fmt_ist(t['ts_open'])} at {t['fill_price']:.2f}, "
                   f"sold at {t['exit_price']:.2f}.")
    else:
        out.append(f"- BOUGHT {t['ticker']}: {t['qty']:.3f} shares at {t['fill_price']:.2f} ({t['notional']:,.0f} USD), "
                   f"{timeutil.fmt_ist(t['ts_open'])}, config v{t['config_version']}.")
    out.append(f"    Why: {t['reason']}")
    out.append(f"    News ({t['source']}): {t['headline']}")
    out.append(f"    Link: {t['url']}")
    if t.get("archive_url"):
        out.append(f"    Archive copy: {t['archive_url']}")
    return out


def _plan_for_open(max_preview: int = 4) -> list[str]:
    cands = news.candidates(limit=max_preview)
    if not cands:
        return ["No overnight news on the 60 watched stocks is waiting to be assessed. Nothing is planned for the open "
                "unless something arrives before 09:35 ET."]
    lines = []
    for c in cands:
        d = None
        if config.env("LLM_API_KEY") and len(lines) < max_preview:
            try:
                d, _ = decide.decide(c, preview=True)
            except Exception:
                d = None
        if d:
            min_conf = float(configstore.active().get("min_confidence", 0.5))
            if d.confidence >= min_conf:
                lead = f"leaning to buy if it passes every rule (model confidence {d.confidence:.2f})"
            else:
                lead = f"watching only, below the {min_conf:.2f} confidence bar so it will not be bought (model confidence {d.confidence:.2f})"
            lines.append(f"- {d.ticker}: {lead}. {d.thesis}")
        else:
            lines.append(f"- {', '.join(c['tickers'])}: will be assessed at the open ({c['source']}, weight {c['weight']:.2f}): {c['headline'][:140]}")
        lines.append(f"    Link: {c['url']}")
    lines.append("Nothing is bought before the market opens. Each idea must still pass every rule at 09:35 ET or later.")
    return lines


def build() -> tuple[str, str, str]:
    since = _since()
    cfg = configstore.active()
    p = stats.portfolio()
    bought = db.query("SELECT * FROM trades WHERE ts_open > ? ORDER BY ts_open", (since,))
    sold = db.query("SELECT * FROM trades WHERE status = 'closed' AND exit_ts > ? ORDER BY exit_ts", (since,))
    still_open = [t for t in p["open"]]
    ist_now = timeutil.ist()
    L: list[str] = []
    L.append(f"Anchorline Capital: nightly report, {ist_now.strftime('%a %-d %b %Y')} (sent {ist_now.strftime('%H:%M')} IST)")
    L.append("Mode: PAPER trading only. No real money.")
    L.append(configstore.banner(cfg))
    L.append("")
    L.append(f"Portfolio: {p['equity']:,.2f} USD ({p['pnl']:+,.2f} USD, {p['pnl_pct']:+.2f}% since start). "
             f"Cash {p['cash']:,.2f}. Open positions: {p['open_count']}.")
    L.append(f"Completed round trips: {p['closed_count']} / {p['target']}.")
    L.append("")
    L.append(f"=== Since the last report ({timeutil.fmt_ist(since)}) ===")
    if bought or sold:
        for t in bought:
            L += _trade_lines(t, closed=False)
        for t in sold:
            L += _trade_lines(t, closed=True)
    else:
        L.append("Nothing was bought or sold.")
        top = stats.rejection_summary(since)
        n_items = db.one("SELECT COUNT(*) AS n FROM news_items WHERE fetched_at > ?", (since,))["n"]
        n_llm = db.one("SELECT COUNT(*) AS n FROM llm_calls WHERE ts > ? AND purpose = 'decide'", (since,))["n"]
        why = []
        if cfg["paused"]:
            why.append("trading is paused by the current config")
        if top:
            why.append("candidates were rejected by the rules: " + ", ".join(f"{r.replace('_', ' ')} x{n}" for r, n in top))
        if not top and not cfg["paused"]:
            why.append("no news item was strong enough to assess, or the market was closed")
        L.append(f"Why: {'; '.join(why)}. ({n_items} news items on watched stocks were ingested, {n_llm} were assessed.)")
        L.append("A quiet day is acceptable: a trade without a good reason is worse than no trade.")
    L.append("")
    L.append("=== Earlier trades ===")
    older_open = [t for t in still_open if t["ts_open"] <= since]
    if older_open:
        for t in older_open:
            u = f"{t['unrealized_pct']:+.2f}%" if t.get("unrealized_pct") is not None else "n/a"
            L.append(f"- {t['ticker']}: still OPEN, day {t['days_held']} of max {cfg['max_hold_days']}, unrealised {u}. "
                     f"Bought at {t['fill_price']:.2f} on {timeutil.fmt_ist(t['ts_open'])}. News: {t['url']}")
    else:
        L.append("No older positions are open.")
    closed_recent = db.query("SELECT * FROM trades WHERE status = 'closed' AND exit_ts <= ? ORDER BY exit_ts DESC LIMIT 5", (since,))
    for t in closed_recent:
        L.append(f"- {t['ticker']}: CLOSED {t['pnl_pct']:+.2f}% ({t['exit_reason']}), held {t['days_held']} day(s). News: {t['url']}")
    L.append("")
    L.append("=== Plan for the open (about 20:00 IST / 09:30 ET) ===")
    try:
        L += _plan_for_open()
    except Exception as e:
        L.append(f"Could not read overnight news just now ({config.scrub(e)[:80]}). The system will assess news at the open.")
    L.append("")
    base = _base_url()
    if base:
        L.append(f"Dashboards: {base}/karthik  {base}/family  {base}/anand")
    L.append(f"Config: {configstore.banner(cfg)}")
    text = "\n".join(L)
    subject = (f"Anchorline report {ist_now.strftime('%-d %b')}: {len(bought)} bought, {len(sold)} sold, "
               f"{p['closed_count']}/{p['target']} round trips, {p['pnl_pct']:+.2f}%")
    return subject, text, to_html(text)


def to_html(text: str) -> str:
    esc = htmllib.escape(text)
    esc = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', esc)
    out = []
    for line in esc.split("\n"):
        if line.startswith("===") and line.endswith("==="):
            out.append(f"<h3 style='margin:18px 0 6px'>{line.strip('= ')}</h3>")
        elif line.startswith("    "):
            out.append(f"<div style='margin-left:22px;color:#333'>{line.strip()}</div>")
        else:
            out.append(f"<div>{line or '&nbsp;'}</div>")
    return ("<div style=\"font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;font-size:14px;"
            "line-height:1.5;max-width:720px\">" + "".join(out) + "</div>")


def send_nightly(force: bool = False) -> bool:
    """Always sends, even with zero trades. Idempotent per IST date unless forced."""
    key = timeutil.ist().date().isoformat()
    stale = db.one("SELECT ts FROM job_keys WHERE name = 'report' AND k = ?", (key,))
    if stale and stale["ts"] < timeutil.minus(15 * 60) and not db.one(
            "SELECT 1 FROM outbound_emails WHERE kind = 'report' AND ok = 1 AND ts >= ?", (stale["ts"],)):
        db.release_key("report", key)  # a restart killed the send mid-way: let this tick retry
    if not force and not db.claim_key("report", key):
        return False
    try:
        subject, text, html = build()
    except Exception as e:  # even if building fails, send something honest
        db.log_event("report", f"report build failed: {config.scrub(e)[:200]}", "error")
        subject = f"Anchorline report {timeutil.ist().strftime('%-d %b')}: partial"
        text = (f"The full report could not be built ({config.scrub(e)[:120]}). The system is still running in paper mode.\n"
                f"{configstore.banner()}")
        html = to_html(text)
    ok = mailer.send(config.REPORT_TO, subject, text, html, kind="report")
    if ok:
        db.touch_job("report")
    else:
        db.release_key("report", key)  # so the next tick retries
    return ok
