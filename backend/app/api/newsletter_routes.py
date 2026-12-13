"""Weekly newsletter API.

/api/newsletter/*: the unsubscribe link in every issue (no sign-in; the random token in the link
identifies the person). ``POST /api/newsletter/unsubscribe?t=…`` is also the one-click
List-Unsubscribe URL that Gmail and Apple Mail call (RFC 8058), so it accepts requests from other
origins. /api/account/newsletter: the signed-in person's own setting. /api/admin/newsletter*: the
on/off switch, the coming issue's note and subject, a preview and a test send.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.accounts import Identity
from app.api.billing import require_admin
from app.config import get_settings
from app.models import NewsletterIssue, User
from app.newsletter import (
    default_subject,
    ensure_token,
    issue_for,
    preview,
    send_time,
    set_subscribed,
    state,
    subscriber_counts,
    upcoming_week,
    user_by_token,
    utcnow,
)
from app.notify import send
from app.partners import mask_email
from app.tenancy import system_session

router = APIRouter(prefix="/api/newsletter", tags=["newsletter"])
account_router = APIRouter(prefix="/api/account", tags=["newsletter"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])

WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(UTC).isoformat() if value else None


# ------------------------------------------------------------------------------- the email link

BAD_LINK = "This unsubscribe link isn't valid. You can turn the newsletter off in Settings."


def _by_token(t: str) -> dict[str, Any]:
    with system_session() as db:
        user = user_by_token(db, t)
        if user is None:
            raise HTTPException(404, BAD_LINK)
        return {"email": mask_email(user.email), "subscribed": user.newsletter}


def _change_by_token(t: str, subscribed: bool) -> dict[str, Any]:
    with system_session() as db:
        user = user_by_token(db, t)
        if user is None:
            raise HTTPException(404, BAD_LINK)
        set_subscribed(db, user, subscribed)
        db.commit()
        return {"email": mask_email(user.email), "subscribed": user.newsletter}


@router.get("/status")
def link_status(t: str = Query(default="", max_length=64)) -> dict[str, Any]:
    return _by_token(t)


@router.post("/unsubscribe")
def unsubscribe(t: str = Query(default="", max_length=64)) -> dict[str, Any]:
    # Mail apps send "List-Unsubscribe=One-Click" as a form body; the token in the URL is enough.
    return _change_by_token(t, False)


@router.post("/subscribe")
def resubscribe(t: str = Query(default="", max_length=64)) -> dict[str, Any]:
    return _change_by_token(t, True)


# ------------------------------------------------------------------------------- signed in


def _signed_in_user(request: Request) -> Identity:
    identity: Identity | None = getattr(request.state, "identity", None)
    if identity is None:
        raise HTTPException(401, "Sign in to continue.")
    if identity.user_id is None:
        raise HTTPException(400, "The newsletter needs a personal sign-in (Google or email).")
    return identity


@account_router.get("/newsletter")
def my_newsletter(request: Request) -> dict[str, Any]:
    identity = _signed_in_user(request)
    with system_session() as db:
        user = db.get(User, identity.user_id)
        if user is None:
            raise HTTPException(401, "Sign in to continue.")
        return {"subscribed": user.newsletter, "email": user.email}


class NewsletterChoice(BaseModel):
    subscribed: bool


@account_router.put("/newsletter")
def change_my_newsletter(body: NewsletterChoice, request: Request) -> dict[str, Any]:
    identity = _signed_in_user(request)
    with system_session() as db:
        user = db.get(User, identity.user_id)
        if user is None:
            raise HTTPException(401, "Sign in to continue.")
        set_subscribed(db, user, body.subscribed)
        db.commit()
        return {"subscribed": user.newsletter, "email": user.email}


# ------------------------------------------------------------------------------- admin


def _issue_row(issue: NewsletterIssue) -> dict[str, Any]:
    return {
        "week": issue.week.isoformat(),
        "status": issue.status,
        "subject": issue.subject,
        "articles": len(issue.posts or []),
        "sent": issue.sent_count,
        "failed": issue.failed_count,
        "detail": issue.detail,
        "started_at": _iso(issue.started_at),
        "finished_at": _iso(issue.finished_at),
    }


def _admin_user(db: Any, identity: Identity) -> User:
    user = db.get(User, identity.user_id) if identity.user_id else None
    if user is None:
        raise HTTPException(400, "Sign in with your own account to get a test copy.")
    return user


@admin_router.get("/newsletter")
def admin_newsletter(request: Request) -> dict[str, Any]:
    identity = require_admin(request)
    settings = get_settings()
    now = utcnow()
    with system_session() as db:
        switch = state(db)
        week = upcoming_week(db, now, settings)
        issue = issue_for(db, week)
        to = identity.email or "preview@caegis.club"
        message, articles, detail = preview(db, week, to, identity.name, "preview", settings)
        history = db.scalars(
            select(NewsletterIssue)
            .where(NewsletterIssue.week < week)
            .order_by(NewsletterIssue.week.desc())
            .limit(12)
        ).all()
        out = {
            "enabled": switch.enabled,
            "changed_at": _iso(switch.changed_at),
            "changed_by": switch.changed_by,
            "auto_after": _iso(switch.auto_after),
            "schedule": {
                "weekday": WEEKDAYS[settings.newsletter_weekday],
                "hour": settings.newsletter_hour,
                "timezone": settings.newsletter_timezone,
            },
            "postal_address": settings.newsletter_postal_address,
            "email_configured": settings.email_configured,
            **subscriber_counts(db),
            "upcoming": {
                "week": week.isoformat(),
                "send_at": send_time(week, settings).isoformat(),
                "status": issue.status,
                "subject": issue.subject,
                "default_subject": default_subject(articles),
                "note": issue.note,
                "detail": detail or issue.detail,
                "sent": issue.sent_count,
                "articles": [a.as_dict() for a in articles],
                "preview_subject": message.subject,
                "preview_html": message.html,
            },
            "issues": [_issue_row(i) for i in history],
        }
        db.commit()
        return out


class SwitchChange(BaseModel):
    enabled: bool
    # While off: True = switch on by itself when the first customer signs up from now on.
    auto: bool | None = None


@admin_router.put("/newsletter")
def admin_switch_newsletter(body: SwitchChange, request: Request) -> dict[str, Any]:
    identity = require_admin(request)
    now = utcnow()
    with system_session() as db:
        switch = state(db)
        if switch.enabled != body.enabled:
            switch.enabled = body.enabled
            switch.changed_at = now
            switch.changed_by = identity.email[:254]
        if body.enabled or body.auto is False:
            switch.auto_after = None
        elif body.auto and switch.auto_after is None:
            switch.auto_after = now
        db.commit()
        return {"enabled": switch.enabled, "auto_after": _iso(switch.auto_after)}


class UpcomingChange(BaseModel):
    subject: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=4000)
    skip: bool = False


@admin_router.put("/newsletter/upcoming")
def admin_edit_upcoming(body: UpcomingChange, request: Request) -> dict[str, Any]:
    require_admin(request)
    settings = get_settings()
    with system_session() as db:
        week = upcoming_week(db, utcnow(), settings)
        issue = issue_for(db, week)
        if issue.status not in {"draft", "skipped"}:
            raise HTTPException(409, "This issue is already going out; it can't be changed now.")
        issue.subject = body.subject.strip()
        issue.note = body.note.strip()
        issue.status = "skipped" if body.skip else "draft"
        issue.detail = "Skipped by an administrator." if body.skip else ""
        db.commit()
        return _issue_row(issue)


@admin_router.post("/newsletter/test")
def admin_test_newsletter(request: Request) -> dict[str, Any]:
    """Email the coming issue, as it stands now, to the administrator who asked."""
    identity = require_admin(request)
    settings = get_settings()
    with system_session() as db:
        user = _admin_user(db, identity)
        token = ensure_token(user)
        week = upcoming_week(db, utcnow(), settings)
        message, articles, detail = preview(db, week, user.email, user.name, token, settings)
        db.commit()
    if detail:
        raise HTTPException(502, detail)
    test = replace(message, subject=f"[Test] {message.subject}")
    if not send(test, settings):
        raise HTTPException(502, "The test email was not sent. See Emails below for the reason.")
    return {"sent_to": user.email, "articles": len(articles)}
