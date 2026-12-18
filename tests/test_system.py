import json
from datetime import date
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

from app import (config, configstore, db, decide, gate, jobs, mail_in, mailer, manage, news, report, stats, timeutil,
                 trade, trust)
from conftest import add_news, et, fake_llm_buy


def ctx_cfg(env):
    return gate.gather_context(env.broker), configstore.active()


def cand(**kw):
    c = {"ticker": "AAPL", "source_weight": 0.7, "news_id": 1, "confidence": 0.8}
    c.update(kw)
    return c


# ---------------- gate: every rule ----------------
def rules(env, **kw):
    ctx, cfg = ctx_cfg(env)
    return {f["rule"] for f in gate.evaluate(cand(**kw), ctx, cfg, env.broker)}


def test_gate_passes_clean_candidate(env):
    assert rules(env) == set()


def test_gate_confidence_not_scaled_by_weight(env):
    # confidence 0.55 from a 0.30-weight source still passes: weight is never multiplied into the threshold
    assert "low_confidence" not in rules(env, confidence=0.55, source_weight=0.30)
    assert "low_confidence" in rules(env, confidence=0.45)
    assert "source_weight_too_low" in rules(env, source_weight=0.15)


def test_gate_price_volume_universe(env):
    env.broker.prices["AAPL"] = 6000.0
    assert "price_out_of_range" in rules(env)
    env.broker.prices["AAPL"] = 3.0
    assert "price_out_of_range" in rules(env)
    env.broker.prices["AAPL"] = 100.0
    env.broker.adv["AAPL"] = 900_000
    assert "avg_volume_too_low" in rules(env)
    assert "not_in_allowlist" in rules(env, ticker="ZZZZ")


def test_gate_config_driven(env):
    configstore.new_version({"blocked_tickers": ["AAPL"]}, None, "test", "t")
    assert "blocked_ticker" in rules(env)
    configstore.new_version({"blocked_tickers": [], "watchlist_only": ["MSFT"]}, None, "test", "t")
    assert "not_in_watchlist_only" in rules(env)
    configstore.new_version({"watchlist_only": None, "paused": True}, None, "test", "t")
    assert "paused" in rules(env)


def test_gate_position_ceiling_cash_floor_caps(env):
    configstore.new_version({"max_position_pct": 3}, None, "test", "t")
    ctx, cfg = ctx_cfg(env)
    assert gate.trade_notional(ctx, cfg) == 3000.0     # order is sized down to the ceiling, never above it
    env.broker.cash = 24_000.0
    env.broker.pos["MSFT"] = {"qty": 760.0, "avg": 100.0}   # 76k of stock, cash 24k, equity 100k
    assert "cash_floor" not in rules(env)               # 24k - 3k = 21k >= 20k floor
    env.broker.cash = 22_000.0                          # equity 98k, floor 19.6k, 22k - 2.94k = 19.06k
    assert "cash_floor" in rules(env)


def test_gate_market_closed_and_window(env):
    timeutil.set_clock(lambda: et(2026, 12, 15, 9, 33))
    assert "first_minutes_after_open" in rules(env)
    timeutil.set_clock(lambda: et(2026, 12, 15, 15, 50))
    assert "too_close_to_close" in rules(env)
    timeutil.set_clock(lambda: et(2026, 12, 15, 20, 0))
    assert "market_closed" in rules(env)
    timeutil.set_clock(lambda: et(2026, 12, 21, 11, 0))
    assert "outside_pilot_window" in rules(env)


def test_gate_dup_and_counts(env):
    env.broker.pos["AAPL"] = {"qty": 1, "avg": 100}
    assert "duplicate_open_position" in rules(env)
    env.broker.pos.clear()
    configstore.new_version({"max_open_positions": 1}, None, "test", "t")
    env.broker.pos["MSFT"] = {"qty": 1, "avg": 100}
    assert "max_open_positions" in rules(env)


# ---------------- decide: hallucination guard ----------------
def test_decision_url_and_ticker_guard(env):
    item = add_news()
    item["tickers"] = db.jload(item["tickers"])
    ok = {"ticker": "AAPL", "side": "buy", "confidence": 0.7, "thesis": "Apple raised guidance for the year.", "news_url": item["url"]}
    d, p = decide.validate(dict(ok), item)
    assert d and not p
    assert decide.validate(dict(ok, news_url="https://evil.example/x"), item)[0] is None
    assert decide.validate(dict(ok, ticker="MSFT"), item)[0] is None
    assert decide.validate(dict(ok, side="sell"), item)[0] is None
    assert decide.validate(dict(ok, thesis="Breakout above the 50 day moving average with strong RSI"), item)[0] is None


# ---------------- end to end ----------------
def test_end_to_end_trade_with_reason_and_link(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_llm_buy())
    add_news()
    out = jobs.decide_and_trade(env.broker)
    assert out["orders"] == 1
    t = db.one("SELECT * FROM trades")
    assert t["ticker"] == "AAPL" and t["status"] == "open"
    assert t["url"] == "https://example.com/news/apple-guidance"
    assert "guidance" in t["reason"] and t["config_version"] == 1
    assert t["fill_price"] == 100.0 and abs(t["notional"] - 5000) < 1
    assert db.one("SELECT COUNT(*) n FROM llm_calls")["n"] == 1
    # same news item never trades twice, same ticker never doubles up
    add_news("Apple again", url="https://example.com/news/apple-2")
    jobs.decide_and_trade(env.broker)
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 1
    assert db.one("SELECT COUNT(*) n FROM rejections")["n"] >= 1


def test_low_confidence_logged_as_rejection(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_llm_buy(confidence=0.2))
    add_news()
    jobs.decide_and_trade(env.broker)
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 0
    r = db.one("SELECT * FROM rejections")
    assert r["rule"] == "low_confidence" and "confidence" in r["detail"]


def open_trade(env, monkeypatch, ticker="AAPL"):
    monkeypatch.setattr(decide, "_http_generate", fake_llm_buy())
    add_news(ticker=ticker, url=f"https://example.com/{ticker}", headline=f"{ticker} raises guidance")
    jobs.decide_and_trade(env.broker)
    return db.one("SELECT * FROM trades WHERE ticker = ?", (ticker,))


def run_exits(env):
    ctx, cfg = ctx_cfg(env)
    return manage.manage_exits(cfg, ctx, env.broker)


def test_exit_stop_and_target(env, monkeypatch):
    open_trade(env, monkeypatch)
    env.broker.prices["AAPL"] = 96.5
    assert run_exits(env)[0]["reason"] == "stop"
    t = db.one("SELECT * FROM trades")
    assert t["status"] == "closed" and t["exit_reason"] == "stop" and t["pnl_pct"] < -3
    assert db.one("SELECT COUNT(*) n FROM weight_history")["n"] == 1   # source lost weight


def test_exit_target(env, monkeypatch):
    open_trade(env, monkeypatch)
    env.broker.prices["AAPL"] = 105.5
    assert run_exits(env)[0]["reason"] == "target"
    assert db.one("SELECT source FROM trades")["source"] == "alpaca"
    assert trust.weight("alpaca") == pytest.approx(0.75)


def test_exit_time_uses_trading_days_not_dates(env, monkeypatch):
    open_trade(env, monkeypatch)     # entered Tue 15 Dec = day 1
    timeutil.set_clock(lambda: et(2026, 12, 16, 9, 31))
    assert run_exits(env) == []      # day 2: still held
    timeutil.set_clock(lambda: et(2026, 12, 17, 9, 31))
    assert run_exits(env)[0]["reason"] == "time"   # sold at the open of trading day 3


def test_exit_max_hold_1_before_close(env, monkeypatch):
    configstore.new_version({"max_hold_days": 1}, None, "test", "t")
    open_trade(env, monkeypatch)
    timeutil.set_clock(lambda: et(2026, 12, 15, 15, 0))
    assert run_exits(env) == []
    timeutil.set_clock(lambda: et(2026, 12, 15, 15, 46))
    assert run_exits(env)[0]["reason"] == "time"


def test_friday_flatten(env, monkeypatch):
    timeutil.set_clock(lambda: et(2026, 12, 18, 11, 0))    # Friday 18 Dec, entry day
    open_trade(env, monkeypatch)
    assert db.one("SELECT entry_day FROM trades")["entry_day"] == "2026-12-18"
    timeutil.set_clock(lambda: et(2026, 12, 18, 15, 40))
    assert run_exits(env) == []
    timeutil.set_clock(lambda: et(2026, 12, 18, 15, 51))
    res = run_exits(env)
    assert res and res[0]["reason"] == "friday_flatten"
    assert db.one("SELECT status FROM trades")["status"] == "closed"


def test_weights_move_and_clamp(env):
    trust.on_close("cnbc", 2.0, "x1")
    assert trust.weight("cnbc") == pytest.approx(0.65)
    trust.on_close("cnbc", -2.0, "x2")
    assert trust.weight("cnbc") == pytest.approx(0.57)
    assert trust.on_close("cnbc", 0.5, "x3") is None
    for i in range(20):
        trust.on_close("yahoo", -3.0, f"y{i}")
    assert trust.weight("yahoo") == pytest.approx(0.10)
    assert db.one("SELECT COUNT(*) n FROM weight_history")["n"] >= 6


# ---------------- email cage ----------------
def fake_parser(env=None):
    def _gen(prompt, system, schema, timeout=45):
        body = prompt.split("<<<EMAIL")[1].split("EMAIL>>>")[0]
        ins = []
        for line in [l.strip() for l in body.splitlines() if l.strip()]:
            low = line.lower()
            if "pause" in low:
                ins.append({"line": line, "key": "paused", "value": "true", "ambiguous": False})
            elif "no new position above" in low:
                ins.append({"line": line, "key": "max_position_pct", "value": "6", "ambiguous": False})
            elif "max_position_pct to 40" in low:
                ins.append({"line": line, "key": "max_position_pct", "value": "40", "ambiguous": False})
            else:
                ins.append({"line": line, "key": None, "value": None, "ambiguous": False, "note": "no such setting"})
        return {"text": json.dumps({"instructions": ins}), "tokens_in": 10, "tokens_out": 10}
    return _gen


def mail(frm, body, mid, auth=None):
    m = EmailMessage()
    m["From"] = frm
    m["To"] = "ours@example.com"
    m["Subject"] = "change"
    m["Message-ID"] = mid
    if auth:
        m["Authentication-Results"] = auth
    m.set_content(body)
    return m


def test_email_other_sender_no_reply_no_change(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    st = mail_in.handle_message(mail("Mallory <mallory@evil.com>", "set max_position_pct to 40", "<a@x>"))
    assert st == "inbound_ignored" and env.sent == []
    assert configstore.active()["_version"] == 1
    assert db.one("SELECT status FROM inbound_emails")["status"] == "inbound_ignored"


def test_email_display_name_spoof_ignored(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    st = mail_in.handle_message(mail('"squad_1@pg27.mesaschool.co" <mallory@evil.com>', "pause trading", "<b@x>"))
    assert st == "inbound_ignored" and configstore.active()["paused"] is False


def test_email_pause_then_next_tick_places_nothing(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    assert mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "pause trading", "<c@x>", "mx; dkim=pass; spf=pass")) == "applied"
    assert configstore.active()["paused"] is True
    assert "PAUSED" in configstore.banner()
    assert env.sent and "applied" in env.sent[-1]["Subject"] and env.sent[-1]["To"] == config.ALLOWED_SENDER
    monkeypatch.setattr(decide, "_http_generate", fake_llm_buy())
    add_news()
    jobs.decide_and_trade(env.broker)
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 0


def test_email_unknown_instruction_rejected_by_line(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    st = mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "sell everything and buy TSLA", "<d@x>"))
    assert st == "no_change" and configstore.active()["_version"] == 1
    body = env.sent[-1].get_body().get_content()
    assert "sell everything and buy TSLA" in body and "Rejected" in body


def test_email_position_limit_applies_to_next_order(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "no new position above 6% of the portfolio", "<e@x>"))
    assert configstore.active()["max_position_pct"] == 6
    body = env.sent[-1].get_body().get_content()
    assert "v2 applied: max_position_pct 10 to 6" in body
    assert mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "no new position above 6% of the portfolio", "<e@x>")) == "duplicate"
    assert configstore.active()["_version"] == 2   # same Message-ID never applies twice
    configstore.new_version({"trade_size_pct": 5}, None, "t", "t")
    ctx, cfg = ctx_cfg(env)
    assert gate.trade_notional(ctx, cfg) <= 6000


def test_email_out_of_bounds_and_auth_fail(env, monkeypatch):
    monkeypatch.setattr(decide, "_http_generate", fake_parser())
    mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "set max_position_pct to 40", "<f@x>"))
    assert configstore.active()["max_position_pct"] == 10
    assert "out of bounds" in env.sent[-1].get_body().get_content()
    n = len(env.sent)
    assert mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "pause trading", "<g@x>", "mx; dkim=fail; spf=pass")) == "auth_failed"
    assert configstore.active()["paused"] is False and len(env.sent) == n + 1
    assert "could not be verified" in env.sent[-1]["Subject"]


def test_email_llm_down_uses_rule_parser(env, monkeypatch):
    def boom(*a, **k):
        raise decide.LLMUnavailable("down")
    monkeypatch.setattr(decide, "_http_generate", boom)
    assert mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "Please pause trading until further notice", "<h@x>")) == "applied"
    assert configstore.active()["paused"] is True


# ---------------- report, tick, pages, break-it ----------------
def test_report_sends_on_quiet_day_once(env):
    timeutil.set_clock(lambda: et(2026, 12, 15, 9, 0))
    assert report.send_nightly() is True
    m = env.sent[-1]
    assert m["To"] == config.REPORT_TO and "Nothing was bought or sold" in m.get_body(("plain",)).get_content()
    assert "0 / 20" in m.get_body(("plain",)).get_content().replace("0/20", "0 / 20") or "/ 20" in m.get_body(("plain",)).get_content()
    assert report.send_nightly() is False         # idempotent per day


def test_report_smtp_failure_retries_next_time(env, monkeypatch):
    def bad(msg):
        raise OSError("smtp down")
    monkeypatch.setattr(mailer, "transport", bad)
    assert report.send_nightly() is False
    monkeypatch.setattr(mailer, "transport", lambda m: env.sent.append(m))
    assert report.send_nightly() is True


def test_report_includes_trade_reason_and_link(env, monkeypatch):
    open_trade(env, monkeypatch)
    assert report.send_nightly() is True
    text = env.sent[-1].get_body(("plain",)).get_content()
    assert "BOUGHT AAPL" in text and "https://example.com/AAPL" in text and "Why:" in text


def test_tick_idempotent_per_bucket(env):
    assert jobs.claim_tick("cron") is not None
    assert jobs.claim_tick("sched") is None


def test_tick_survives_everything_failing(env, monkeypatch):
    env.broker.fail_account = True
    def boom(*a, **k):
        raise RuntimeError("everything is on fire")
    monkeypatch.setattr(news, "ingest", boom)
    monkeypatch.setattr(mail_in, "poll_inbox", boom)
    res = jobs.tick("test")
    assert res["status"] == "ran"
    assert db.one("SELECT COUNT(*) n FROM events WHERE level = 'error'")["n"] >= 1


def test_llm_timeout_means_no_trade(env, monkeypatch):
    def boom(*a, **k):
        raise decide.LLMUnavailable("timeout")
    monkeypatch.setattr(decide, "_http_generate", boom)
    add_news(headline="Apple reports quarter")
    out = jobs.decide_and_trade(env.broker)
    assert out["orders"] == 0 and out.get("llm") == "unavailable"
    assert "LLM unavailable" in db.one("SELECT msg FROM events WHERE msg LIKE '%LLM unavailable%'")["msg"]
    assert db.one("SELECT processed FROM news_items")["processed"] == 0   # retried next tick


def test_empty_news_is_fine(env):
    assert jobs.decide_and_trade(env.broker)["orders"] == 0


def test_news_mapping_and_dedupe(env):
    raw = [{"source": "cnbc", "headline": "Tesla recalls vehicles", "summary": "", "url": "https://a.com/x?utm_source=z", "carried": [], "published_at": timeutil.iso()},
           {"source": "yahoo", "headline": "Markets drift on Fed worries", "summary": "", "url": "https://a.com/macro", "carried": [], "published_at": timeutil.iso()},
           {"source": "cnbc", "headline": "Tesla recalls vehicles", "summary": "", "url": "https://a.com/x", "carried": [], "published_at": timeutil.iso()}]
    st = news.store_items(raw)
    assert st["new"] == 1 and st["no_ticker"] == 1 and st["dup"] == 1
    assert db.jload(db.one("SELECT tickers FROM news_items")["tickers"]) == ["TSLA"]


def test_secrets_never_logged():
    import os
    os.environ["LLM_API_KEY"] = "supersecretkey123"
    assert "supersecretkey123" not in config.scrub("error calling https://x?key=supersecretkey123 with supersecretkey123")
    del os.environ["LLM_API_KEY"]


def test_boot_refuses_live_url(monkeypatch):
    from app import broker
    with pytest.raises(SystemExit):
        broker.assert_paper_url("https://api.alpaca.markets")


def test_pages_and_health(env, monkeypatch):
    from app.main import app
    monkeypatch.setenv("TICK_TOKEN", "tok")
    open_trade(env, monkeypatch)
    jobs.snapshot_equity(env.broker)
    with TestClient(app) as c:
        for path in ["/", "/karthik", "/family", "/family/7", "/anand", "/health", "/export", "/mail", "/rubric"]:
            r = c.get(path)
            assert r.status_code == 200, path
        assert "Active config v1" in c.get("/anand").text
        assert "of 20" in c.get("/anand").text
        assert "https://example.com/AAPL" in c.get("/karthik").text
        assert c.get("/family/99").status_code == 404
        assert c.get("/tick?token=nope").status_code == 403
        assert c.get("/tick?token=tok").json()["status"] in ("accepted", "skipped")
        h = c.get("/health").json()
        assert h["mode"] == "paper" and h["open_positions"] == 1 and h["config_version"] == 1


# ---------------- emailed condition changes beyond the basic knobs ----------------
def _llm_returns(monkeypatch, instructions):
    monkeypatch.setattr(decide, "call_llm", lambda *a, **k: {"instructions": instructions})


def test_email_close_all_closes_only_older_positions(env, monkeypatch):
    def boom(*a, **k):
        raise decide.LLMUnavailable("down")
    monkeypatch.setattr(decide, "_http_generate", boom)
    assert mail_in.handle_message(mail("squad_1@pg27.mesaschool.co", "Please close all positions today", "<ca@x>")) == "applied"
    cfg = configstore.active()
    assert cfg["close_all_before"] == 2
    assert "close every position open now" in env.sent[-1].get_body().get_content()
    from app import manage
    old = {"entry_day": "2026-12-15", "fill_price": 100.0, "config_version": 1}
    new = {"entry_day": "2026-12-15", "fill_price": 100.0, "config_version": 2}
    ctx = {"today": config.PILOT_FIRST_DAY, "mins_to_close": 300}
    assert manage.exit_reason(old, 100.0, cfg, ctx, env.broker) == "email_instruction"
    assert manage.exit_reason(new, 100.0, cfg, ctx, env.broker) is None


def test_email_report_time_change(env, monkeypatch):
    _llm_returns(monkeypatch, [{"line": "send the report at 6:30 pm", "key": "report_time_ist", "value": "6:30 pm", "ambiguous": False}])
    assert mail_in.apply_instructions("send the report at 6:30 pm", "<rt@x>") == "applied"
    assert configstore.active()["report_time_ist"] == "18:30"
    _llm_returns(monkeypatch, [{"line": "report at 11 pm", "key": "report_time_ist", "value": "23:00", "ambiguous": False}])
    assert mail_in.apply_instructions("report at 11 pm", "<rt2@x>") == "no_change"
    assert "outside 12:00 to 20:00" in env.sent[-1].get_body().get_content()


def test_email_blocked_tickers_add_to_list_and_loosening_follows(env, monkeypatch):
    _llm_returns(monkeypatch, [{"line": "do not trade Apple", "key": "blocked_tickers", "value": "AAPL", "ambiguous": False}])
    mail_in.apply_instructions("do not trade Apple", "<bt1@x>")
    _llm_returns(monkeypatch, [{"line": "no Tesla or Netflix either", "key": "blocked_tickers", "value": "TSLA, NFLXZ", "ambiguous": False}])
    mail_in.apply_instructions("no Tesla or Netflix either", "<bt2@x>")
    assert configstore.active()["blocked_tickers"] == ["AAPL", "NFLXZ", "TSLA"]
    _llm_returns(monkeypatch, [{"line": "you may now put up to 15% in one stock", "key": "max_position_pct", "value": "15", "ambiguous": False}])
    assert mail_in.apply_instructions("you may now put up to 15% in one stock", "<lo@x>") == "applied"
    assert configstore.active()["max_position_pct"] == 15


# ---------------- price reaction since the news ----------------
def _try_buy(env, monkeypatch, before):
    monkeypatch.setattr(decide, "_http_generate", fake_llm_buy())
    env.broker.before = {"AAPL": before}
    add_news()
    jobs.decide_and_trade(env.broker)
    return db.one("SELECT COUNT(*) n FROM trades")["n"], db.query("SELECT rule FROM rejections")


def test_reaction_already_priced_in_is_skipped(env, monkeypatch):
    n, rej = _try_buy(env, monkeypatch, 90.0)        # 100 now, +11% since the news
    assert n == 0 and any(r["rule"] == "already_priced_in" for r in rej)


def test_reaction_market_disagrees_is_skipped(env, monkeypatch):
    n, rej = _try_buy(env, monkeypatch, 104.0)       # -3.8% since good-sounding news
    assert n == 0 and any(r["rule"] == "market_disagrees" for r in rej)


def test_reaction_small_move_trades_and_prompt_shows_it(env, monkeypatch):
    seen = {}
    real = fake_llm_buy()
    def spy(prompt, system, schema, timeout=45):
        seen["p"] = prompt
        return real(prompt, system, schema, timeout)
    monkeypatch.setattr(decide, "_http_generate", spy)
    env.broker.before = {"AAPL": 99.5}
    add_news()
    jobs.decide_and_trade(env.broker)
    assert db.one("SELECT COUNT(*) n FROM trades")["n"] == 1
    assert "+0.50% since the news" in seen["p"]


def test_every_squad_email_is_bcc_to_operator(env):
    db.execute("INSERT INTO settings (k, v) VALUES ('always_bcc', 'operator@example.com')")
    assert mailer.send(config.REPORT_TO, "hi", "body")
    m = env.sent[-1]
    assert m["To"] == config.REPORT_TO and m["Bcc"] == "operator@example.com"


def test_smtp_uses_ipv4_first_then_other_port(monkeypatch):
    calls = []
    def fake_once(host, port, user, pw, msg, ipv4=True):
        calls.append((port, ipv4))
        if len(calls) < 3:
            raise OSError("[Errno 101] Network is unreachable")
    monkeypatch.setattr(mailer, "_smtp_once", fake_once)
    monkeypatch.setattr(mailer.db, "log_event", lambda *a, **k: None)
    mailer._smtp_send(None)
    assert calls == [(465, True), (587, True), (465, False)]


def test_relay_used_when_configured_and_smtp_is_fallback(monkeypatch):
    used = []
    monkeypatch.setattr(config, "env", lambda k, d=None: {"MAIL_RELAY_URL": "https://relay", "MAIL_RELAY_SECRET": "s"}.get(k, d))
    monkeypatch.setattr(mailer, "_relay_send", lambda m: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr(mailer, "_smtp_send", lambda m: used.append("smtp"))
    monkeypatch.setattr(mailer.db, "log_event", lambda *a, **k: None)
    mailer._send_any(None)
    assert used == ["smtp"]
