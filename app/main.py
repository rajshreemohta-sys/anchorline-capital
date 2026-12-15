"""FastAPI app: pages, /tick, /health, /export. One process serves pages and runs the scheduler."""
from __future__ import annotations

import hmac
import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import broker as broker_mod
from . import config, configstore, db, jobs, news, stats, timeutil, trust

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))


def boot() -> None:
    """Boot assertions. Refuse to start if this is not paper trading."""
    broker_mod.assert_paper_url(config.env("ALPACA_BASE_URL", "https://paper-api.alpaca.markets"))
    db.init_schema()
    configstore.seed()
    trust.seed()
    if os.environ.get("ANCHORLINE_TEST") == "1":
        return
    try:
        acct = broker_mod.get_broker().account()
        db.log_event("startup", f"Alpaca paper account verified: {acct['account_number']} status={acct['status']} "
                                f"equity={acct['equity']:.2f}. Mode: PAPER")
    except Exception as e:
        db.log_event("startup", f"could not read Alpaca account yet ({config.scrub(e)[:150]}); will retry each tick", "error")
    threading.Thread(target=news.startup_feed_test, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    boot()
    if os.environ.get("ANCHORLINE_TEST") != "1":
        from . import scheduler
        scheduler.start()
    yield
    if os.environ.get("ANCHORLINE_TEST") != "1":
        from . import scheduler
        scheduler.stop()


app = FastAPI(title="Anchorline Capital", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


# --- helpers --------------------------------------------------------------------------------------
def _fmt_money(v, sign=False):
    if v is None:
        return "n/a"
    return f"{v:+,.2f}" if sign else f"{v:,.2f}"


def _fmt_pct(v):
    return "n/a" if v is None else f"{v:+.2f}%"


templates.env.filters["money"] = _fmt_money
templates.env.filters["pct"] = _fmt_pct
templates.env.filters["ist"] = timeutil.fmt_ist
templates.env.filters["et"] = timeutil.fmt_et
templates.env.filters["ago"] = timeutil.ago


def render(request: Request, name: str, **ctx):
    cfg = configstore.active()
    try:
        tape = [{"t": x["ticker"], "price": x.get("current_price"), "pct": x.get("unrealized_pct")}
                for x in stats.portfolio()["open"]]
    except Exception:
        tape = []
    base = {"request": request, "banner": configstore.banner(cfg), "paused": cfg["paused"], "cfg": cfg,
            "now_ist": timeutil.fmt_ist(timeutil.iso()), "tape": tape}
    base.update(ctx)
    return templates.TemplateResponse(request, name, base)


def _shares(p: dict, fam: int = 1):
    """One family's equal 1/14 share."""
    n = config.FAMILIES
    return {"family": fam, "value": p["equity"] / n, "start": config.STARTING_EQUITY / n, "pnl": p["pnl"] / n,
            "pnl_pct": p["pnl_pct"]}


# --- pages ----------------------------------------------------------------------------------------
def _families() -> list[dict]:
    """Family list with display names. Set FAMILY_NAMES="Sharma,Mehta,..." (comma separated, in order) to name them."""
    names = [x.strip() for x in (config.env("FAMILY_NAMES", "") or "").split(",") if x.strip()]
    out = []
    for i in range(1, config.FAMILIES + 1):
        nm = names[i - 1] if i <= len(names) else ""
        out.append({"n": i, "label": f"Family {i}: {nm}" if nm else f"Family {i}"})
    return out


@app.get("/")
def index(request: Request):
    p = stats.portfolio()
    return render(request, "index.html", p=p, families=_families(), page="home")


@app.get("/anand")
def anand(request: Request):
    p = stats.portfolio()
    series = stats.equity_series()
    chart = stats.svg_line([v for _, v in series])
    today = timeutil.today_et().isoformat()
    todays = db.query("SELECT * FROM trades WHERE entry_day = ? OR substr(exit_ts,1,10) = ?", (today, today))
    if p["open"]:
        line = f"{p['open_count']} position(s) open: " + ", ".join(t["ticker"] for t in p["open"]) + "."
    else:
        line = "Nothing is open right now."
    line += f" Today: {len([t for t in todays if t['entry_day'] == today])} bought, " \
            f"{len([t for t in todays if t['status'] == 'closed' and (t['exit_ts'] or '')[:10] == today])} sold."
    return render(request, "anand.html", p=p, chart=chart, line=line, page="anand")


@app.get("/family")
def family_index(request: Request):
    p = stats.portfolio()
    return render(request, "family_index.html", sh=_shares(p), families=_families(), page="family")


@app.get("/family/{n}")
def family(request: Request, n: int = 1):
    if not 1 <= n <= config.FAMILIES:
        raise HTTPException(404, "No such family. Families are 1 to 14.")
    p = stats.portfolio()
    sh = _shares(p, n)
    series = stats.equity_series()
    chart = stats.svg_line([v / config.FAMILIES for _, v in series])
    recent = stats.trades(12)
    for t in recent:
        if t["status"] == "closed":
            t["plain"] = (f"Sold {t['ticker']} after {t['days_held'] or '?'} day(s), {t['pnl_pct']:+.2f}% "
                          f"(your share {t['pnl_usd'] / config.FAMILIES:+,.2f} USD). Exit: {t['exit_reason'].replace('_', ' ')}.")
        else:
            t["plain"] = f"Bought {t['ticker']}. Still held."
    fams = _families()
    return render(request, "family.html", p=p, sh=sh, chart=chart, recent=recent, n=n, page="family", families=fams,
                  label=fams[n - 1]["label"], prev_n=n - 1 if n > 1 else config.FAMILIES, next_n=n + 1 if n < config.FAMILIES else 1)


@app.get("/karthik")
def karthik(request: Request):
    p = stats.portfolio()
    series = stats.equity_series()
    return render(
        request, "karthik.html", p=p, trades=stats.trades(300), rejections=stats.rejections(80),
        costs=stats.daily_costs(7), weights=trust.all_weights(), whist=trust.history(40),
        feeds=db.query("SELECT * FROM feed_status ORDER BY source"), health=stats.health(),
        chart=stats.svg_line([v for _, v in series]), labels={k: v["label"] for k, v in config.SOURCES.items()},
        configs=db.query("SELECT version, applied_at, source, summary FROM config_versions ORDER BY version DESC LIMIT 10"),
        emails=db.query("SELECT ts, sender, subject, status FROM inbound_emails ORDER BY id DESC LIMIT 10"),
        discrepancies=db.query("SELECT * FROM discrepancies ORDER BY id DESC LIMIT 10"),
        page="karthik")


@app.get("/mail")
def mailbox(request: Request):
    sent = db.query("SELECT * FROM outbound_emails ORDER BY id DESC LIMIT 60")
    delivered = [m for m in sent if m["ok"] == 1]
    failed = len([m for m in sent if m["ok"] != 1])
    inbound = db.query("SELECT * FROM inbound_emails ORDER BY id DESC LIMIT 60")
    for m in inbound:  # only the authorised sender's messages are shown in full
        m["show_body"] = (m["sender"] or "").lower() == config.ALLOWED_SENDER.lower()
    return render(request, "mail.html", delivered=delivered, failed=failed, inbound=inbound,
                  mailbox=config.env("MAIL_ADDRESS", ""), allowed=config.ALLOWED_SENDER, page="mail")


@app.get("/rubric")
def rubric(request: Request):
    rows = stats.compliance()
    counts = {k: len([r for r in rows if r["status"] == k]) for k in ("met", "on track", "waiting", "failing")}
    return render(request, "rubric.html", rows=rows, counts=counts, assumptions=config.ASSUMPTIONS, page="rubric")


# --- ops --------------------------------------------------------------------------------------------
@app.get("/health")
def health():
    h = stats.health()
    return JSONResponse(h)


@app.api_route("/tick", methods=["GET", "POST"])
def tick_endpoint(token: str = ""):
    expected = config.env("TICK_TOKEN")
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(403, "bad token")
    return jobs.tick_async("cron-job.org")


EXPORT_TABLES = ["trades", "rejections", "news_items", "decisions", "llm_calls", "weight_history", "config_versions",
                 "inbound_emails", "outbound_emails", "events", "equity_snapshots", "link_checks", "discrepancies",
                 "feed_status", "ticks"]


@app.get("/export")
def export(table: str = ""):
    """JSON export of the logs. No secrets are ever stored in these tables."""
    if table:
        if table not in EXPORT_TABLES:
            raise HTTPException(404, "unknown table")
        return JSONResponse({table: _export_rows(table, 5000)})
    return JSONResponse({t: _export_rows(t, 2000) for t in EXPORT_TABLES})


def _export_rows(table: str, limit: int) -> list[dict]:
    rows = db.query(f"SELECT * FROM {table} ORDER BY 1 DESC LIMIT {int(limit)}")
    if table == "inbound_emails":  # other people's mail is logged, but not published in full
        for r in rows:
            r["body"] = (r["body"] or "")[:300]
    return rows
