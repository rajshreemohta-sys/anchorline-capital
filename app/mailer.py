"""Outbound email. The only recipient the app will ever write to is REPORT_TO (== ALLOWED_SENDER)."""
from __future__ import annotations

import smtplib
import socket
import ssl
import time
from email.message import EmailMessage

from . import config, db, timeutil


def _ipv4_socket(host: str, port: int, timeout) -> socket.socket:
    """Connect over IPv4 only. The host has no IPv6 route, and Gmail's IPv6 address gave 'Network is unreachable'."""
    last = None
    for *_, addr in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM):
        try:
            return socket.create_connection(addr, timeout)
        except OSError as e:
            last = e
    raise last or OSError(f"no IPv4 address for {host}")


class _SMTP4(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return _ipv4_socket(host, port, timeout)


class _SMTP4SSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        return self.context.wrap_socket(_ipv4_socket(host, port, timeout), server_hostname=self._host)


def _smtp_once(host: str, port: int, user: str, pw: str, msg: EmailMessage | None, ipv4: bool = True) -> None:
    """Send msg (or, with msg=None, only connect and log in: a check that sends nothing)."""
    ctx = ssl.create_default_context()
    if port == 465:
        cls = _SMTP4SSL if ipv4 else smtplib.SMTP_SSL
        with cls(host, port, context=ctx, timeout=20) as s:
            s.login(user, pw)
            if msg is not None:
                s.send_message(msg)
    else:
        cls = _SMTP4 if ipv4 else smtplib.SMTP
        with cls(host, port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(user, pw)
            if msg is not None:
                s.send_message(msg)


def smtp_check() -> dict:
    """Connect and log in on each port and address family; sends no email."""
    host = config.env("SMTP_HOST", "smtp.gmail.com")
    user, pw = config.env("MAIL_ADDRESS"), config.env("MAIL_APP_PASSWORD")
    out = {}
    for port in (465, 587):
        for fam, v4 in (("ipv4", True), ("default", False)):
            try:
                _smtp_once(host, port, user, pw, None, ipv4=v4)
                out[f"{port}_{fam}"] = "ok"
            except Exception as e:
                out[f"{port}_{fam}"] = config.scrub(e)[:80]
    return out


def _smtp_send(msg: EmailMessage) -> None:
    """Try the configured port, then the other Gmail port (465 SSL <-> 587 STARTTLS) in case one is blocked."""
    host = config.env("SMTP_HOST", "smtp.gmail.com")
    port = int(config.env("SMTP_PORT", "465") or 465)
    user = config.env("MAIL_ADDRESS")
    pw = config.env("MAIL_APP_PASSWORD")
    last = None
    other = 587 if port == 465 else 465
    for p, v4 in ((port, True), (other, True), (port, False)):
        try:
            return _smtp_once(host, p, user, pw, msg, ipv4=v4)
        except (OSError, smtplib.SMTPException) as e:
            last = e
            db.log_event("mail", f"smtp port {p} ({'ipv4' if v4 else 'default'}) failed: {config.scrub(e)[:120]}", "warn")
    raise last


def _relay_send(msg: EmailMessage) -> None:
    """Send through the Google Apps Script relay on the system's own Gmail account, over HTTPS (the host blocks
    SMTP ports). Recipients are still fixed here: To is squad_1 and Bcc is the mandatory copy."""
    import requests

    text = msg.get_body(("plain",)).get_content() if msg.is_multipart() else msg.get_content()
    html_part = msg.get_body(("html",)) if msg.is_multipart() else None
    payload = {"secret": config.env("MAIL_RELAY_SECRET"), "to": msg["To"], "bcc": msg["Bcc"] or "",
               "subject": msg["Subject"], "text": text, "html": html_part.get_content() if html_part else ""}
    r = requests.post(config.env("MAIL_RELAY_URL"), json=payload, timeout=60, allow_redirects=True)
    try:
        ok = r.json().get("ok")
    except ValueError:
        ok = False
    if r.status_code != 200 or not ok:
        raise OSError(f"mail relay failed: HTTP {r.status_code} {r.text[:120]}")


def _send_any(msg: EmailMessage) -> None:
    """HTTPS relay first when configured, SMTP as the fallback."""
    if config.env("MAIL_RELAY_URL") and config.env("MAIL_RELAY_SECRET"):
        try:
            return _relay_send(msg)
        except Exception as e:
            db.log_event("mail", f"relay failed, trying SMTP: {config.scrub(e)[:150]}", "warn")
    return _smtp_send(msg)


transport = _send_any  # tests replace this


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
