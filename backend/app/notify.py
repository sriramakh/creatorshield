"""Email: sign-in links, welcome after payment, usage and billing alerts, the weekly newsletter.

Sent through Resend (EMAIL_PROVIDER=resend, RESEND_API_KEY). With no provider configured, emails are
logged as "skipped" (development). Every attempt is recorded in ``email_log`` without its body,
since
bodies can hold sign-in links. Sending never raises: a failed email must not fail a payment webhook
or a sign-in request.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass

import httpx

from app.config import Settings, get_settings
from app.models import EmailLog
from app.tenancy import system_session

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    kind: str
    action_url: str | None = None
    action_label: str | None = None
    # A complete HTML body (the newsletter); otherwise one is made from ``text``.
    html: str | None = None
    # Extra headers, such as List-Unsubscribe.
    headers: tuple[tuple[str, str], ...] = ()


def _html(message: Email) -> str:
    paragraphs = "".join(
        f'<p style="margin:0 0 14px">{html.escape(p).replace(chr(10), "<br>")}</p>'
        for p in message.text.strip().split("\n\n")
    )
    button = ""
    if message.action_url and message.action_label:
        button = (
            f'<p style="margin:22px 0"><a href="{html.escape(message.action_url, quote=True)}" '
            'style="background:#4f7cff;color:#fff;text-decoration:none;padding:12px 20px;'
            f'border-radius:8px;font-weight:600;display:inline-block">{html.escape(message.action_label)}</a></p>'
        )
    return (
        '<div style="font-family:Inter,Segoe UI,Arial,sans-serif;font-size:15px;line-height:1.55;'
        'color:#1b2233;max-width:560px">'
        f"{paragraphs}{button}"
        '<p style="margin:24px 0 0;color:#6b7590;font-size:13px">Caegis · caegis.club</p></div>'
    )


def _record(to: str, message: Email, status: str, detail: str = "") -> None:
    try:
        with system_session() as db:
            db.add(
                EmailLog(
                    to=to[:254],
                    kind=message.kind[:48],
                    subject=message.subject[:300],
                    status=status,
                    detail=detail[:2000],
                )
            )
            db.commit()
    except Exception:  # pragma: no cover - logging must never break sending
        log.exception("could not record email %s", message.kind)


def send(message: Email, settings: Settings | None = None) -> bool:
    """Send one email. Returns True if the provider accepted it."""
    settings = settings or get_settings()
    to = message.to.strip()
    if not to:
        return False
    text = message.text
    if message.action_url:
        text = f"{text}\n\n{message.action_label or 'Open'}: {message.action_url}"
    if not settings.email_configured:
        log.info("email not sent (no provider configured): %s to %s", message.kind, to)
        _record(to, message, "skipped", "EMAIL_PROVIDER is not configured")
        return False
    assert settings.resend_api_key is not None
    try:
        response = httpx.post(
            settings.resend_api_url,
            headers={"Authorization": f"Bearer {settings.resend_api_key.get_secret_value()}"},
            json={
                "from": settings.email_from,
                "to": [to],
                "reply_to": settings.email_reply_to,
                "subject": message.subject,
                "text": text,
                "html": message.html or _html(message),
                **({"headers": dict(message.headers)} if message.headers else {}),
            },
            timeout=httpx.Timeout(15.0, connect=5.0),
        )
    except httpx.HTTPError as exc:
        log.warning("email %s to %s failed: %s", message.kind, to, exc)
        _record(to, message, "failed", type(exc).__name__)
        return False
    if response.status_code >= 300:
        log.warning("email %s to %s refused: HTTP %s", message.kind, to, response.status_code)
        _record(to, message, "failed", f"HTTP {response.status_code}: {response.text[:300]}")
        return False
    _record(to, message, "sent", str(response.json().get("id", ""))[:100])
    return True


def send_all(messages: list[Email]) -> None:
    """For BackgroundTasks: send after the response, one by one."""
    for message in messages:
        send(message)


def owner_emails(
    subject: str, text: str, kind: str, settings: Settings | None = None
) -> list[Email]:
    settings = settings or get_settings()
    return [
        Email(to=addr, subject=f"[Caegis] {subject}", text=text, kind=kind)
        for addr in settings.owner_notify_emails
        if addr.strip()
    ]
