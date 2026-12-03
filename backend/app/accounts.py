"""Accounts: workspaces, users, sign-in sessions and emailed sign-in links.

Everything here runs in a system session (these tables have no row-level security) and never touches
customer data. Secrets (session cookies, sign-in links) are random 32-byte tokens; only their
SHA-256
is stored, so a database leak does not let anyone sign in.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import AuthSession, LoginToken, User, Workspace
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[A-Za-z0-9.-]{1,252}\.[A-Za-z]{2,63}$")
SESSION_TOUCH_SECONDS = 600


def normalize_email(value: str | None) -> str:
    email = (value or "").strip().lower()
    return email if EMAIL_RE.match(email) and len(email) <= 254 else ""


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------- workspaces


def ensure_default_workspace(db: Session) -> None:
    """The pilot workspace (and the only one in development without login)."""
    db.execute(
        pg_insert(Workspace)
        .values(
            id=DEFAULT_WORKSPACE_ID,
            created_at=now(),
            updated_at=now(),
            name="Pilot workspace",
            kind="agency",
            plan="pilot",
            status="active",
            review_limit=None,
            usage_alerts=[],
            notes="",
        )
        .on_conflict_do_nothing(index_elements=["id"])
    )


def workspace_open(ws: Workspace, at: datetime | None = None) -> bool:
    """True when the workspace may start new reviews (paid up, not suspended)."""
    at = at or now()
    if ws.status == "suspended":
        return False
    return ws.paid_until is None or ws.paid_until > at


# ------------------------------------------------------------------------------- identities


@dataclass(frozen=True)
class Identity:
    workspace_id: uuid.UUID
    method: str  # google | email | password | basic | local
    user_id: uuid.UUID | None = None
    email: str = ""
    name: str = ""
    is_admin: bool = False
    session_hash: str | None = None


def is_admin_email(email: str, settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    return bool(email) and email in {normalize_email(e) for e in settings.admin_emails}


def create_session(
    db: Session, workspace_id: uuid.UUID, method: str, user_id: uuid.UUID | None = None
) -> str:
    """A new signed-in browser. Returns the cookie value (only its hash is stored)."""
    token = secrets.token_urlsafe(32)
    db.add(
        AuthSession(
            token_hash=token_hash(token),
            expires_at=now() + timedelta(days=get_settings().session_days),
            user_id=user_id,
            workspace_id=workspace_id,
            method=method,
        )
    )
    if user_id is not None:
        db.execute(update(User).where(User.id == user_id).values(last_login_at=now()))
    return token


# A short in-process cache: a page load sends many API requests with the same cookie.
_CACHE: dict[str, tuple[float, Identity | None]] = {}
_CACHE_SECONDS = 15.0


def forget_session(token: str) -> None:
    _CACHE.pop(token_hash(token), None)


def resolve_session(token: str) -> Identity | None:
    """The identity behind a session cookie, or None (unknown, expired, user disabled)."""
    if not token or len(token) > 200:
        return None
    key = token_hash(token)
    hit = _CACHE.get(key)
    mono = time.monotonic()
    if hit and hit[0] > mono:
        return hit[1]
    identity = _load_session(key)
    _CACHE[key] = (mono + _CACHE_SECONDS, identity)
    if len(_CACHE) > 5000:
        for k in list(_CACHE)[:1000]:
            _CACHE.pop(k, None)
    return identity


def _load_session(key: str) -> Identity | None:
    settings = get_settings()
    at = now()
    with system_session() as db:
        row = db.get(AuthSession, key)
        if row is None or row.expires_at <= at:
            return None
        user = db.get(User, row.user_id) if row.user_id else None
        if row.user_id and (user is None or not user.active):
            return None
        ws = db.get(Workspace, row.workspace_id)
        if ws is None or ws.status == "suspended":
            return None
        if (at - row.last_seen_at).total_seconds() > SESSION_TOUCH_SECONDS:
            row.last_seen_at = at
            row.expires_at = at + timedelta(days=settings.session_days)
            db.commit()
        email = user.email if user else ""
        return Identity(
            workspace_id=row.workspace_id,
            method=row.method,
            user_id=user.id if user else None,
            email=email,
            name=user.name if user else "",
            is_admin=bool(user and (user.is_admin or is_admin_email(email, settings))),
            session_hash=key,
        )


def end_session(token: str) -> None:
    forget_session(token)
    with system_session() as db:
        db.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash(token)))
        db.commit()


def end_user_sessions(db: Session, user_id: uuid.UUID) -> None:
    db.execute(delete(AuthSession).where(AuthSession.user_id == user_id))
    _CACHE.clear()


# ------------------------------------------------------------------------------- sign-in links


def issue_login_token(db: Session, user: User, ttl: timedelta) -> str:
    token = secrets.token_urlsafe(32)
    db.add(LoginToken(token_hash=token_hash(token), expires_at=now() + ttl, user_id=user.id))
    return token


def can_sign_in(db: Session, user: User) -> bool:
    ws = db.get(Workspace, user.workspace_id)
    return user.active and ws is not None and ws.status != "suspended"


def consume_login_token(db: Session, token: str) -> User | None:
    """Single use: the token is spent even if it is then refused."""
    if not token or len(token) > 200:
        return None
    row = db.get(LoginToken, token_hash(token), with_for_update=True)
    if row is None or row.used_at is not None or row.expires_at <= now():
        return None
    row.used_at = now()
    user = db.get(User, row.user_id)
    return user if user is not None and can_sign_in(db, user) else None


def login_link(token: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return f"{settings.frontend_url.rstrip('/')}/login/verify#token={token}"


# ------------------------------------------------------------------------------- users


def find_user(db: Session, email: str) -> User | None:
    return db.scalar(select(User).where(User.email == email)) if email else None


def create_customer(
    db: Session, email: str, *, name: str = "", workspace_name: str = "", kind: str = "creator"
) -> User:
    """A new workspace with its first (owner) user. The caller sets plan and limits."""
    ws = Workspace(name=workspace_name or name or email, kind=kind, plan="manual", status="active")
    db.add(ws)
    db.flush()
    user = User(email=email, name=name, workspace_id=ws.id, role="owner")
    db.add(user)
    db.flush()
    return user


TRIAL_PLAN = "trial"


def create_trial(db: Session, email: str, *, name: str = "") -> User:
    """A self-service sign-up: a creator workspace with TRIAL_REVIEWS free reviews in total."""
    user = create_customer(db, email, name=name, workspace_name=email)
    ws = db.get(Workspace, user.workspace_id)
    assert ws is not None
    ws.plan = TRIAL_PLAN
    ws.review_limit = get_settings().trial_reviews
    return user


def purge_expired_auth(db: Session) -> None:
    at = now()
    db.execute(delete(AuthSession).where(AuthSession.expires_at < at))
    db.execute(delete(LoginToken).where(LoginToken.expires_at < at - timedelta(days=1)))
