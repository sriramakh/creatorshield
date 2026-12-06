"""Billing endpoints: Razorpay and Paddle webhooks (public, signature-verified) and the admin page."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.accounts import (
    Identity,
    create_customer,
    end_user_sessions,
    find_user,
    issue_login_token,
    login_link,
    normalize_email,
)
from app.billing import paddle
from app.billing.razorpay import PLAN_LABELS, process_delivery, verify_signature
from app.billing.usage import usage_summary
from app.config import get_settings
from app.models import BillingEvent, BillingSubscription, EmailLog, User, Workspace
from app.notify import Email, send_all
from app.tenancy import system_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["billing"])

MAX_WEBHOOK_BYTES = 512 * 1024


@router.post("/billing/razorpay/webhook", include_in_schema=False)
async def razorpay_webhook(request: Request, background: BackgroundTasks) -> dict[str, str]:
    settings = get_settings()
    secret = (
        settings.razorpay_webhook_secret.get_secret_value()
        if settings.razorpay_webhook_secret
        else ""
    )
    if not secret:
        raise HTTPException(503, "Webhook is not configured.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "Payload too large.")
    if not verify_signature(body, request.headers.get("x-razorpay-signature", ""), secret):
        log.warning("Razorpay webhook with an invalid signature")
        raise HTTPException(400, "Invalid signature.")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except ValueError:
        raise HTTPException(400, "Invalid JSON.") from None
    event_id = request.headers.get("x-razorpay-event-id") or hashlib.sha256(body).hexdigest()
    outcome, emails = await anyio.to_thread.run_sync(process_delivery, event_id, payload)
    log.info("Razorpay %s %s: %s", payload.get("event"), event_id, outcome)
    if emails:
        background.add_task(send_all, emails)
    return {"status": "ok"}


@router.post("/billing/paddle/webhook", include_in_schema=False)
async def paddle_webhook(request: Request, background: BackgroundTasks) -> dict[str, str]:
    settings = get_settings()
    secret = (
        settings.paddle_webhook_secret.get_secret_value() if settings.paddle_webhook_secret else ""
    )
    if not secret:
        raise HTTPException(503, "Webhook is not configured.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise HTTPException(413, "Payload too large.")
    if not paddle.verify_signature(
        body,
        request.headers.get("paddle-signature", ""),
        secret,
        tolerance_seconds=settings.paddle_signature_tolerance_seconds,
    ):
        log.warning("Paddle webhook with an invalid signature")
        raise HTTPException(400, "Invalid signature.")
    try:
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("not an object")
    except ValueError:
        raise HTTPException(400, "Invalid JSON.") from None
    event_id = str(payload.get("event_id") or "") or hashlib.sha256(body).hexdigest()
    outcome, emails = await anyio.to_thread.run_sync(paddle.process_delivery, event_id, payload)
    log.info("Paddle %s %s: %s", payload.get("event_type"), event_id, outcome)
    if emails:
        background.add_task(send_all, emails)
    return {"status": "ok"}


# ------------------------------------------------------------------------------- admin


def require_admin(request: Request) -> Identity:
    identity: Identity | None = getattr(request.state, "identity", None)
    if identity is None or not identity.is_admin:
        raise HTTPException(403, "Administrators only.")
    return identity


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


@router.get("/admin/accounts")
def admin_accounts(request: Request) -> list[dict[str, Any]]:
    require_admin(request)
    with system_session() as db:
        rows = db.scalars(select(Workspace).order_by(Workspace.created_at.desc())).all()
        users = db.scalars(select(User)).all()
        subs = db.scalars(select(BillingSubscription)).all()
        by_ws: dict[uuid.UUID, list[User]] = {}
        for u in users:
            by_ws.setdefault(u.workspace_id, []).append(u)
        out = []
        for ws in rows:
            last_login = max(
                (u.last_login_at for u in by_ws.get(ws.id, []) if u.last_login_at), default=None
            )
            out.append(
                {
                    "id": str(ws.id),
                    "name": ws.name,
                    "kind": ws.kind,
                    "plan": ws.plan,
                    "plan_label": PLAN_LABELS.get(ws.plan, ws.plan),
                    "status": ws.status,
                    "review_limit": ws.review_limit,
                    "paid_until": _iso(ws.paid_until),
                    "created_at": _iso(ws.created_at),
                    "notes": ws.notes,
                    "users": [
                        {
                            "email": u.email,
                            "active": u.active,
                            "google": bool(u.google_sub),
                            "admin": u.is_admin,
                        }
                        for u in by_ws.get(ws.id, [])
                    ],
                    "last_login_at": _iso(last_login),
                    "usage": usage_summary(db, ws),
                    "subscriptions": [
                        {
                            "id": s.id,
                            "kind": s.kind,
                            "status": s.status,
                            "current_end": _iso(s.current_end),
                        }
                        for s in subs
                        if s.workspace_id == ws.id
                    ],
                }
            )
        db.commit()
        return out


class NewAccount(BaseModel):
    email: str = Field(max_length=254)
    name: str = Field(default="", max_length=200)
    kind: str = Field(default="creator", pattern="^(creator|agency)$")
    review_limit: int | None = Field(default=100, ge=1, le=100_000)
    days: int | None = Field(default=30, ge=1, le=3650)  # None: no end date
    send_invite: bool = True


@router.post("/admin/accounts", status_code=201)
def admin_create_account(
    body: NewAccount, request: Request, background: BackgroundTasks
) -> dict[str, Any]:
    """A complimentary or invoiced account (no Razorpay payment)."""
    require_admin(request)
    settings = get_settings()
    email = normalize_email(body.email)
    if not email:
        raise HTTPException(422, "Enter a valid email address.")
    with system_session() as db:
        if find_user(db, email) is not None:
            raise HTTPException(409, "An account with this email already exists.")
        user = create_customer(
            db, email, name=body.name, workspace_name=body.name or email, kind=body.kind
        )
        ws = db.get(Workspace, user.workspace_id)
        assert ws is not None
        ws.plan = "manual"
        ws.review_limit = body.review_limit
        ws.cycle_anchor = datetime.now(UTC)
        ws.paid_until = datetime.now(UTC) + timedelta(days=body.days) if body.days else None
        emails: list[Email] = []
        if body.send_invite:
            token = issue_login_token(db, user, timedelta(days=settings.welcome_link_days))
            emails.append(
                Email(
                    to=email,
                    subject="You've been invited to Caegis",
                    text=(
                        "You have a Caegis account. Sign in with the button below (the link "
                        f"works once, for {settings.welcome_link_days} days), or choose "
                        '"Continue with Google" on '
                        f"the sign-in page using {email}."
                    ),
                    kind="invite",
                    action_url=login_link(token, settings),
                    action_label="Sign in to Caegis",
                )
            )
        db.commit()
        if emails:
            background.add_task(send_all, emails)
        return {"id": str(ws.id), "email": email}


class AccountChange(BaseModel):
    status: str | None = Field(default=None, pattern="^(active|suspended|cancelled)$")
    review_limit: int | None = Field(default=None, ge=0, le=100_000)
    unlimited: bool = False
    extend_days: int | None = Field(default=None, ge=1, le=3650)
    notes: str | None = Field(default=None, max_length=2000)


@router.patch("/admin/accounts/{workspace_id}")
def admin_update_account(
    workspace_id: uuid.UUID, body: AccountChange, request: Request
) -> dict[str, Any]:
    require_admin(request)
    with system_session() as db:
        ws = db.get(Workspace, workspace_id, with_for_update=True)
        if ws is None:
            raise HTTPException(404, "No such account.")
        if body.status is not None:
            ws.status = body.status
            if body.status == "suspended":
                for u in db.scalars(select(User).where(User.workspace_id == ws.id)).all():
                    end_user_sessions(db, u.id)
        if body.unlimited:
            ws.review_limit = None
        elif body.review_limit is not None:
            ws.review_limit = body.review_limit
        if body.extend_days:
            base = (
                ws.paid_until
                if ws.paid_until and ws.paid_until > datetime.now(UTC)
                else datetime.now(UTC)
            )
            ws.paid_until = base + timedelta(days=body.extend_days)
        if body.notes is not None:
            ws.notes = body.notes
        db.commit()
        return {
            "id": str(ws.id),
            "status": ws.status,
            "review_limit": ws.review_limit,
            "paid_until": _iso(ws.paid_until),
        }


@router.post("/admin/accounts/{workspace_id}/send-link")
def admin_send_link(
    workspace_id: uuid.UUID, request: Request, background: BackgroundTasks
) -> dict[str, int]:
    """Email a fresh sign-in link to the account's users (e.g. a missed welcome email)."""
    require_admin(request)
    settings = get_settings()
    if not settings.email_configured:
        raise HTTPException(
            409, "Email is not set up yet. Use `python -m app.cli login-link EMAIL` on the server."
        )
    with system_session() as db:
        users = db.scalars(
            select(User).where(User.workspace_id == workspace_id, User.active.is_(True))
        ).all()
        if not users:
            raise HTTPException(404, "This account has no active users.")
        emails = []
        for user in users:
            token = issue_login_token(db, user, timedelta(days=settings.welcome_link_days))
            emails.append(
                Email(
                    to=user.email,
                    subject="Your Caegis sign-in link",
                    text=(
                        "Here is a link to sign in to Caegis. It works once, for "
                        f'{settings.welcome_link_days} days. You can also choose "Continue with '
                        f'Google" on the sign-in page using {user.email}.'
                    ),
                    kind="admin_login_link",
                    action_url=login_link(token, settings),
                    action_label="Sign in to Caegis",
                )
            )
        db.commit()
    background.add_task(send_all, emails)
    return {"sent": len(emails)}


@router.get("/admin/activity")
def admin_activity(
    request: Request, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> dict[str, Any]:
    require_admin(request)
    with system_session() as db:
        events = db.scalars(
            select(BillingEvent).order_by(BillingEvent.received_at.desc()).limit(limit)
        ).all()
        emails = db.scalars(
            select(EmailLog).order_by(EmailLog.created_at.desc()).limit(limit)
        ).all()
        db.commit()
        return {
            "billing_events": [
                {
                    "id": e.id,
                    "event": e.event,
                    "entity_id": e.entity_id,
                    "received_at": _iso(e.received_at),
                    "processed": e.processed_at is not None,
                    "outcome": e.outcome,
                }
                for e in events
            ],
            "emails": [
                {
                    "to": m.to,
                    "kind": m.kind,
                    "subject": m.subject,
                    "status": m.status,
                    "at": _iso(m.created_at),
                    "detail": m.detail,
                }
                for m in emails
            ],
        }
