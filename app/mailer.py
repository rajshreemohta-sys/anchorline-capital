"""Outbound email. The only recipient the app will ever write to is REPORT_TO (== ALLOWED_SENDER)."""
from __future__ import annotations

import smtplib
import ssl
import time
from email.message import EmailMessage

from . import config, db, timeutil


def _smtp_once(host: str, port: int, user: str, pw: str, msg: EmailMessage) -> None:
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
            s.login(user, pw)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(user, pw)
            s.send_message(msg)


def _smtp_send(msg: EmailMessage) -> None:
    """Try the configured port, then the other Gmail port (465 SSL <-> 587 STARTTLS) in case one is blocked."""
    host = config.env("SMTP_HOST", "smtp.gmail.com")
    port = int(config.env("SMTP_PORT", "465") or 465)
    user = config.env("MAIL_ADDRESS")
    pw = config.env("MAIL_APP_PASSWORD")
    last = None
    for p in (port, 587 if port == 465 else 465):
        try:
            return _smtp_once(host, p, user, pw, msg)
        except (OSError, smtplib.SMTPException) as e:
            last = e
            db.log_event("mail", f"smtp port {p} failed: {config.scrub(e)[:120]}", "warn")
    raise last


transport = _smtp_send  # tests replace this


def always_bcc() -> list[str]:
    """Team mandate: every email to squad_1 is blind-copied to the operator. The address is kept out of the public
    repo: it lives in the database (settings.always_bcc) or the ALWAYS_BCC env var."""
    raw = config.env("ALWAYS_BCC") or ""
    try:
        row = db.one("SELECT v FROM settings WHERE k = 'always_bcc'")
        raw = (row or {}).get("v") or raw
    except Exception:
        pass
    return [a.strip() for a in raw.replace(";", ",").split(",") if "@" in a]


def send(to: str, subject: str, text: str, html: str | None = None, kind: str = "report", retries: int = 3) -> bool:
    if to.lower() != config.REPORT_TO.lower():
        db.log_event("mail", f"refused to send to {to}: only {config.REPORT_TO} is allowed", "error")
        return False
    msg = EmailMessage()
    msg["From"] = config.env("MAIL_ADDRESS") or "anchorline@localhost"
    msg["To"] = to
    bcc = always_bcc()
    if bcc:
        msg["Bcc"] = ", ".join(bcc)  # smtplib delivers to Bcc and strips the header, so squad_1 never sees it
    else:
        db.log_event("mail", "mandatory Bcc address is not set; sending without it", "error")
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    err = None
    for attempt in range(retries):
        try:
            transport(msg)
            db.insert("outbound_emails", {"ts": timeutil.iso(), "to_addr": to, "subject": subject, "body": text,
                                          "kind": kind, "ok": 1, "error": None})
            db.log_event("mail", f"sent {kind} email to {to}: {subject}")
            return True
        except Exception as e:
            err = config.scrub(e)[:300]
            db.log_event("mail", f"send attempt {attempt + 1} failed: {err}", "warn")
            time.sleep(min(2 ** attempt * 2, 10) if config.env("ANCHORLINE_TEST") != "1" else 0)
    db.insert("outbound_emails", {"ts": timeutil.iso(), "to_addr": to, "subject": subject, "body": text,
                                  "kind": kind, "ok": 0, "error": err})
    return False
