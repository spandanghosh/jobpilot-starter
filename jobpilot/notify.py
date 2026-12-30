"""Daily email: where jobpilot applied today, with links. Sent over SMTP (Gmail app password
works). Credentials come only from environment variables (GitHub secrets):

  SMTP_USER       sending account, e.g. you@gmail.com
  SMTP_PASSWORD   app password for that account (not your normal password)
  NOTIFY_TO       optional: where the report goes (comma-separated); defaults to SMTP_USER
  SMTP_HOST/PORT  optional, default smtp.gmail.com:465

Fallback: if these are missing or sending fails, nothing crashes; the reason is returned so the
run report shows it, and the nightly GitHub issue (which GitHub also emails you) still goes out.
"""

from __future__ import annotations

import html
import logging
import os
import smtplib
import ssl
from datetime import date
from email.message import EmailMessage

log = logging.getLogger(__name__)


def smtp_settings(env=os.environ) -> tuple[dict | None, str]:
    user, pwd = env.get("SMTP_USER", ""), env.get("SMTP_PASSWORD", "")
    to = env.get("NOTIFY_TO", "").strip() or user  # default: send the report to yourself
    missing = [k for k, v in (("SMTP_USER", user), ("SMTP_PASSWORD", pwd)) if not v.strip()]
    if missing:
        return None, "email not configured (missing " + ", ".join(missing) + ")"
    recipients = [a.strip() for a in to.split(",") if "@" in a]
    if not recipients:
        return None, "NOTIFY_TO has no valid address"
    port = env.get("SMTP_PORT", "465")
    return {
        "host": env.get("SMTP_HOST", "smtp.gmail.com"),
        "port": int(port) if port.isdigit() else 465,
        "user": user.strip(),
        "password": pwd,
        "to": recipients,
    }, ""


def build_daily_email(tracker, day: str | None = None, run_errors: list[str] | None = None) -> tuple[str, str, str]:
    """Returns (subject, plain_text, html). Lists every job applied today with its link, then
    jobs waiting for your click, then any errors the runs contained."""
    day = day or date.today().isoformat()
    applied = tracker.rows("applied_on", (day,))
    review = tracker.rows("needs_review")
    subject = f"jobpilot {day}: applied to {len(applied)}, {len(review)} waiting for you"

    def line(r, extra=""):
        return f"{r['company']} | {r['title']} | {r['location'] or r['market'] or ''} | {r['url']}{extra}"

    text = [f"jobpilot daily report, {day}", "", f"APPLIED TODAY ({len(applied)})"]
    text += [f"{i}. {line(r)}" for i, r in enumerate(applied, 1)] or ["(none today)"]
    text += ["", f"WAITING FOR YOUR CLICK ({len(review)})"]
    text += [f"{i}. {line(r, '  -> ' + (r['note'] or ''))}" for i, r in enumerate(review[:40], 1)] or ["(none)"]
    if run_errors:
        text += ["", "ERRORS CONTAINED (runs continued)"] + [f"- {e}" for e in run_errors[:20]]

    def rows_html(rows, with_note=False):
        if not rows:
            return "<p><i>none</i></p>"
        out = [
            "<table cellpadding='6' style='border-collapse:collapse;font:14px sans-serif'>",
            "<tr style='background:#eef3f8'><th align='left'>#</th><th align='left'>Company</th>"
            "<th align='left'>Role</th><th align='left'>Location</th><th align='left'>Link</th>"
            + ("<th align='left'>Why waiting</th>" if with_note else "")
            + "</tr>",
        ]
        for i, r in enumerate(rows, 1):
            out.append(
                "<tr style='border-bottom:1px solid #e3e3e3'>"
                f"<td>{i}</td><td>{html.escape(r['company'])}</td><td>{html.escape(r['title'])}</td>"
                f"<td>{html.escape(r['location'] or r['market'] or '')}</td>"
                f"<td><a href='{html.escape(r['url'])}'>open</a></td>"
                + (f"<td>{html.escape(r['note'] or '')}</td>" if with_note else "")
                + "</tr>"
            )
        out.append("</table>")
        return "".join(out)

    body = [
        f"<h2 style='font:600 18px sans-serif'>jobpilot, {day}</h2>",
        f"<h3 style='font:600 15px sans-serif'>Applied today ({len(applied)})</h3>",
        rows_html(applied),
        f"<h3 style='font:600 15px sans-serif'>Waiting for your click ({len(review)})</h3>",
        rows_html(review[:40], with_note=True),
    ]
    if run_errors:
        body += ["<h3 style='font:600 15px sans-serif'>Errors contained (runs continued)</h3><ul>"]
        body += [f"<li>{html.escape(e)}</li>" for e in run_errors[:20]] + ["</ul>"]
    return subject, "\n".join(text), "".join(body)


def send_email(subject: str, text: str, html_body: str, env=os.environ, smtp_factory=None) -> tuple[bool, str]:
    settings, why = smtp_settings(env)
    if not settings:
        return False, why
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, settings["user"], ", ".join(settings["to"])
    msg.set_content(text)
    msg.add_alternative(f"<html><body>{html_body}</body></html>", subtype="html")
    factory = smtp_factory or (
        lambda: smtplib.SMTP_SSL(settings["host"], settings["port"], context=ssl.create_default_context(), timeout=30)
    )
    last = ""
    for attempt in range(2):  # one retry for transient SMTP hiccups
        try:
            with factory() as s:
                s.login(settings["user"], settings["password"])
                s.send_message(msg)
            return True, f"sent to {len(settings['to'])} recipient(s)"
        except smtplib.SMTPAuthenticationError:
            return False, "SMTP login rejected: check SMTP_USER / SMTP_PASSWORD (use an app password)"
        except (smtplib.SMTPException, OSError) as e:
            last = f"{type(e).__name__}"  # never include server text: it can echo credentials
            log.warning("email attempt %d failed: %s", attempt + 1, last)
    return False, f"email failed after retry: {last}"
