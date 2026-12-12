"""Sign-in: Google, an emailed link, or the pilot's username and password.

All of them end in a session cookie (HttpOnly, Secure, SameSite=Lax) whose value is never stored,
only its hash (app.accounts). Only people with an account can sign in: accounts are created by a
payment (app.billing.razorpay), by an administrator, or (for the emails in ADMIN_EMAILS) on their
first Google sign-in.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
import time
from datetime import timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

import anyio
from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.accounts import (
    TRIAL_PLAN,
    Identity,
    can_sign_in,
    consume_login_token,
    create_session,
    create_trial,
    end_session,
    ensure_default_workspace,
    find_user,
    is_admin_email,
    issue_login_token,
    login_link,
    normalize_email,
    token_hash,
)
from app.auth import AuthBusy, client_address, parse_trusted_proxies, session_cookie_name
from app.billing.razorpay import PLAN_LABELS
from app.billing.usage import usage_summary
from app.config import Settings, get_settings
from app.integrations.common import (
    IntegrationError,
    consume_oauth_state,
    create_oauth_state,
    get_http_client,
    pkce_pair,
)
from app.models import EmailLog, User, Workspace
from app.notify import Email, owner_emails, send_all
from app.partners import REF_COOKIE, attribute, attribute_late, normalize_code
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/auth", tags=["auth"])

LOGIN_BINDING_COOKIE = "cs_login_binding"
GOOGLE_SCOPES = "openid email profile"


# ------------------------------------------------------------------------------- helpers


def _secure(settings: Settings) -> bool:
    return settings.frontend_url.startswith("https://")


def _set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        session_cookie_name(settings),
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        path="/",
    )


def _safe_next(value: str | None) -> str:
    """Only same-site paths: never an absolute URL or a protocol-relative //host."""
    if not value or not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return "/dashboard"
    return value[:500]


def _frontend(path: str, settings: Settings) -> str:
    return settings.frontend_url.rstrip("/") + path


def _rate_limited(key: str, limit: int, window: int) -> bool:
    """True when ``key`` was used more than ``limit`` times in ``window`` seconds (Redis)."""
    try:
        from app.jobs import get_redis

        redis = get_redis()
        name = f"creatorshield:ratelimit:{key}"
        count = redis.incr(name)
        if count == 1:
            redis.expire(name, window)
        return int(count) > limit
    except Exception:  # Redis down: do not lock people out of signing in
        log.warning("rate limiter unavailable")
        return False


def _client(request: Request, settings: Settings) -> str:
    return client_address(request, parse_trusted_proxies(settings.trusted_proxies))


def _admin_user(db: Any, email: str, name: str = "") -> User:
    """An account in the pilot workspace for an address in ADMIN_EMAILS (first sign-in)."""
    ensure_default_workspace(db)
    user = User(
        email=email,
        name=name[:200],
        workspace_id=DEFAULT_WORKSPACE_ID,
        role="owner",
        is_admin=True,
    )
    db.add(user)
    db.flush()
    return user


WELCOME_KINDS = ("welcome", "welcome_signin")


def welcome_email(db: Any, user: User, settings: Settings) -> Email | None:
    """The welcome email for someone's first sign-in; None once they have had one.

    Payers already get a welcome with their sign-in link (kind "welcome"), so this only reaches
    people whose account was made another way (administrators, accounts added on the admin page) or
    whose first welcome could not be sent.
    """
    from sqlalchemy import select

    already = db.scalar(
        select(EmailLog.id)
        .where(
            EmailLog.to == user.email, EmailLog.kind.in_(WELCOME_KINDS), EmailLog.status == "sent"
        )
        .limit(1)
    )
    if already is not None:
        return None
    ws = db.get(Workspace, user.workspace_id)
    plan = ""
    if ws is not None and ws.plan == TRIAL_PLAN:
        plan = (
            f"Your free trial includes {ws.review_limit} video reviews. When you want more, "
            f"subscribe with {user.email} and this account upgrades straight away."
        )
    elif ws is not None:
        plan = f"Your plan: {PLAN_LABELS.get(ws.plan, ws.plan)}"
        plan += f", {ws.review_limit} video reviews a month." if ws.review_limit else "."
    first = (user.name or "").split(" ")[0]
    paragraphs = [
        f"Hi {first}," if first else "Hi,",
        "Welcome to Caegis. You're signed in and ready to go.",
        "Upload a video before you post it (or import one from a connected account). Caegis checks "
        "it against platform and advertising rules and shows each issue at the moment it happens, "
        "why it matters and how to fix it.",
        plan,
        f"Next time, sign in at app.caegis.club with Google or an emailed link using {user.email}.",
        "Questions? Just reply to this email.",
    ]
    return Email(
        to=user.email,
        subject="Welcome to Caegis",
        text="\n\n".join(p for p in paragraphs if p),
        kind="welcome_signin",
        action_url=_frontend("/dashboard", settings),
        action_label="Open Caegis",
    )


# ------------------------------------------------------------------------------- who am I


@router.get("/options")
def options() -> dict[str, bool]:
    """Which sign-in methods the login page should offer."""
    settings = get_settings()
    return {
        "google": settings.google_login_configured,
        "email": settings.email_configured,
        "password": bool(settings.pilot_username and settings.pilot_password_hash),
        "signup": settings.trial_reviews > 0,
    }


def _me(identity: Identity) -> dict[str, Any]:
    with system_session() as db:
        ws = db.get(Workspace, identity.workspace_id)
        if ws is None:
            raise HTTPException(401, "Sign in to continue.")
        usage = usage_summary(db, ws)
        db.commit()
        return {
            "method": identity.method,
            "user": {"email": identity.email, "name": identity.name} if identity.user_id else None,
            "is_admin": identity.is_admin,
            "workspace": {
                "id": str(ws.id),
                "name": ws.name,
                "kind": ws.kind,
                "plan": ws.plan,
                "status": ws.status,
                "paid_until": ws.paid_until.isoformat() if ws.paid_until else None,
            },
            "usage": usage,
        }


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    identity: Identity | None = getattr(request.state, "identity", None)
    if identity is None:
        raise HTTPException(401, "Sign in to continue.")
    if identity.method == "local":
        await anyio.to_thread.run_sync(_ensure_local)
    return await anyio.to_thread.run_sync(_me, identity)


def _ensure_local() -> None:
    with system_session() as db:
        ensure_default_workspace(db)
        db.commit()


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    settings = get_settings()
    token = request.cookies.get(session_cookie_name(settings))
    if token:
        end_session(token)
    response.delete_cookie(session_cookie_name(settings), path="/", secure=_secure(settings))
    return {"ok": True}


# ------------------------------------------------------------------------------- password (pilot)


class PasswordLogin(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=500)


@router.post("/password")
async def password_login(
    body: PasswordLogin, request: Request, response: Response
) -> dict[str, Any]:
    settings = get_settings()
    verifier = getattr(request.app.state, "pilot_verifier", None)
    if verifier is None:
        raise HTTPException(404, "Password sign-in is not available.")
    header = "Basic " + base64.b64encode(f"{body.username}:{body.password}".encode()).decode()
    try:
        ok = await verifier.verify(header, _client(request, settings))
    except AuthBusy:
        raise HTTPException(429, "Too many login attempts. Try again shortly.") from None
    if not ok:
        raise HTTPException(401, "That username and password don't match.")

    def start() -> str:
        with system_session() as db:
            ensure_default_workspace(db)
            token = create_session(db, DEFAULT_WORKSPACE_ID, "password")
            db.commit()
            return token

    _set_session_cookie(response, await anyio.to_thread.run_sync(start), settings)
    return {"ok": True}


# ------------------------------------------------------------------------------- emailed link


SIGNUP_PREFIX = "su."  # "." never appears in sign-in link tokens (token_urlsafe)
_SIGNUP_KEY = "creatorshield:signup:"


def _issue_signup(email: str, settings: Settings, ref: str = "", ref_source: str = "") -> str:
    """A single-use link that creates a trial account for ``email`` when it is opened.

    Kept in Redis (only its hash as the key), so no account exists until the address is confirmed.
    A partner code (typed, or from the referral cookie) travels with it, so the account is credited
    even when the link is opened on another device.
    """
    from app.jobs import get_redis

    token = SIGNUP_PREFIX + secrets.token_urlsafe(32)
    value = json.dumps({"email": email, "ref": ref, "ref_source": ref_source})
    get_redis().set(_SIGNUP_KEY + token_hash(token), value, ex=settings.login_link_minutes * 60)
    return token


def _consume_signup(token: str) -> dict[str, str] | None:
    from app.jobs import get_redis

    raw = get_redis().getdel(_SIGNUP_KEY + token_hash(token))
    if raw is None:
        return None
    text = raw.decode() if isinstance(raw, bytes) else str(raw)
    if not text.startswith("{"):
        return {"email": text, "ref": "", "ref_source": ""}  # links issued before partner codes
    value = json.loads(text)
    return {k: str(value.get(k) or "") for k in ("email", "ref", "ref_source")}


def _referral(typed: str | None, request: Request) -> tuple[str, str]:
    """The partner code for a new account: one the person typed, else the referral cookie."""
    code = normalize_code(typed)
    if code:
        return code, "code"
    cookie = normalize_code(request.cookies.get(REF_COOKIE))
    return (cookie, "link") if cookie else ("", "")


def new_trial_emails(user: User) -> list[Email]:
    return owner_emails(
        f"New free trial: {user.email}",
        f"{user.email} signed up for a free trial.\nWorkspace: {user.workspace_id}",
        "owner_new_trial",
    )


class EmailLinkRequest(BaseModel):
    email: str = Field(max_length=254)
    next: str | None = Field(default=None, max_length=500)
    ref: str | None = Field(default=None, max_length=40)  # a partner code typed at sign-up


@router.post("/email")
def request_email_link(
    body: EmailLinkRequest, request: Request, background: BackgroundTasks
) -> dict[str, bool]:
    """Always answers the same way, so it cannot be used to find out who has an account."""
    settings = get_settings()
    if not settings.email_configured:
        raise HTTPException(404, "Email sign-in is not available.")
    email = normalize_email(body.email)
    if not email:
        raise HTTPException(422, "Enter a valid email address.")
    if _rate_limited(f"email-link:ip:{_client(request, settings)}", 10, 900) or _rate_limited(
        f"email-link:to:{email}", 3, 900
    ):
        raise HTTPException(429, "Too many sign-in emails. Try again in 15 minutes.")
    with system_session() as db:
        user = find_user(db, email)
        if user is None and is_admin_email(email, settings):
            user = _admin_user(db, email)
        if user is None and settings.trial_reviews > 0:
            # New here: a link that starts a free trial once they open it.
            try:
                signup = _issue_signup(email, settings, *_referral(body.ref, request))
            except Exception:
                log.exception("could not issue a sign-up link")
                raise HTTPException(
                    503, "Sign-up is unavailable right now. Try again shortly."
                ) from None
            background.add_task(send_all, [_signup_email(email, signup, settings)])
        elif user is None:
            # No account: tell the address how to get one (the page answers the same either way).
            background.add_task(send_all, [_no_account_email(email, settings)])
        elif can_sign_in(db, user):
            token = issue_login_token(db, user, timedelta(minutes=settings.login_link_minutes))
            db.commit()
            background.add_task(
                send_all,
                [
                    Email(
                        to=email,
                        subject="Your Caegis sign-in link",
                        text=(
                            "Use the button below to sign in to Caegis. The link works once and "
                            f"expires in {settings.login_link_minutes} minutes.\n\n"
                            "If you didn't ask for it, you can ignore this email."
                        ),
                        kind="login_link",
                        action_url=login_link(token, settings),
                        action_label="Sign in to Caegis",
                    )
                ],
            )
        db.commit()
    return {"sent": True}


def _signup_email(email: str, token: str, settings: Settings) -> Email:
    return Email(
        to=email,
        subject="Start your free Caegis trial",
        text=(
            "Confirm your email to create your Caegis account. Your free trial includes "
            f"{settings.trial_reviews} video reviews, no payment needed.\n\n"
            f"The link works once and expires in {settings.login_link_minutes} minutes. "
            "If you didn't ask for it, you can ignore this email and no account is created."
        ),
        kind="signup_link",
        action_url=login_link(token, settings),
        action_label="Create my account",
    )


def _no_account_email(email: str, settings: Settings) -> Email:
    return Email(
        to=email,
        subject="Your Caegis sign-in request",
        text=(
            "Someone (we hope you) asked to sign in to Caegis with this address, but there's no "
            "Caegis account for it yet.\n\n"
            "Accounts are created when you subscribe. Choose a plan and pay with this email "
            "address: your account is ready straight away and we'll email you a sign-in link.\n\n"
            "Already subscribed with a different email? Ask for the sign-in link with that one.\n\n"
            "If you didn't ask for this, you can ignore this email. Questions? Just reply."
        ),
        kind="no_account",
        action_url=settings.pricing_url,
        action_label="See plans",
    )


def _signup_user(db: Any, token: str, owner_mail: list[Email]) -> User | None:
    """The account for a confirmed sign-up link: a new free trial, or the account that the address
    got in the meantime (a payment, say). None when the link is spent, expired or the account is
    suspended."""
    try:
        link = _consume_signup(token)
    except Exception:
        log.exception("could not read a sign-up link")
        raise HTTPException(503, "Sign-up is unavailable right now. Try again shortly.") from None
    if link is None:
        return None
    user = find_user(db, link["email"])
    if user is None:
        user = create_trial(db, link["email"])
        db.flush()
        owner_mail.extend(new_trial_emails(user))
        owner_mail.extend(
            attribute(db, user.workspace_id, link["ref"], link["ref_source"] or "link")
        )
        return user
    if link["ref"] and can_sign_in(db, user):
        owner_mail.extend(attribute_late(db, user.workspace_id, link["ref"]))
    return user if can_sign_in(db, user) else None


class EmailLinkVerify(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/email/verify")
def verify_email_link(
    body: EmailLinkVerify, request: Request, response: Response, background: BackgroundTasks
) -> dict[str, bool]:
    settings = get_settings()
    extra: list[Email] = []
    with system_session() as db:
        if body.token.startswith(SIGNUP_PREFIX):
            user = _signup_user(db, body.token, extra)
        else:
            user = consume_login_token(db, body.token)
            if user is not None:
                extra += attribute_late(db, user.workspace_id, request.cookies.get(REF_COOKIE))
        if user is None:
            db.commit()  # the token is spent even when refused
            raise HTTPException(
                400, "This sign-in link has expired or was already used. Request a new one."
            )
        token = create_session(db, user.workspace_id, "email", user.id)
        welcome = welcome_email(db, user, settings)
        db.commit()
    if welcome is not None:
        extra.insert(0, welcome)
    if extra:
        background.add_task(send_all, extra)
    _set_session_cookie(response, token, settings)
    return {"ok": True}


# ------------------------------------------------------------------------------- Google


@router.get("/google/start", include_in_schema=False)
def google_start(
    next: Annotated[str | None, Query(max_length=500)] = None,
    ref: Annotated[str | None, Query(max_length=40)] = None,
) -> RedirectResponse:
    settings = get_settings()
    if not settings.google_login_configured:
        return RedirectResponse(_frontend("/login?error=google_unavailable", settings), 303)
    verifier, challenge = pkce_pair()
    nonce = secrets.token_urlsafe(24)
    binding = secrets.token_urlsafe(24)
    state = create_oauth_state(
        "google_login",
        {
            "verifier": verifier,
            "nonce": nonce,
            "next": _safe_next(next),
            "ref": normalize_code(ref),
        },
        binding=binding,
    )
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_login_callback,
        "response_type": "code",
        "scope": GOOGLE_SCOPES,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    response = RedirectResponse(f"{settings.google_auth_url}?{urlencode(params)}", 303)
    # Ties the callback to this browser: a login link someone else started cannot be completed here.
    response.set_cookie(
        LOGIN_BINDING_COOKIE,
        binding,
        max_age=settings.oauth_state_ttl_seconds,
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        path="/api/auth/google",
    )
    return response


def _b64json(segment: str) -> dict[str, Any]:
    padded = segment + "=" * (-len(segment) % 4)
    value = json.loads(base64.urlsafe_b64decode(padded.encode()))
    if not isinstance(value, dict):
        raise ValueError("not an object")
    return value


def google_identity(code: str, verifier: str, nonce: str, settings: Settings) -> dict[str, Any]:
    """Exchange the code and check the ID token's claims.

    The ID token comes straight from Google's token endpoint over TLS, which OpenID Connect Core
    (3.1.3.7) accepts in place of checking its signature; issuer, audience, expiry and nonce are
    still checked here.
    """
    assert settings.google_client_secret is not None
    with get_http_client() as http:
        response = http.post(
            settings.google_token_url,
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret.get_secret_value(),
                "redirect_uri": settings.google_login_callback,
                "grant_type": "authorization_code",
                "code_verifier": verifier,
            },
        )
    if response.status_code != 200:
        raise IntegrationError(f"Google token exchange failed ({response.status_code}).", 400)
    id_token = str(response.json().get("id_token") or "")
    parts = id_token.split(".")
    if len(parts) != 3:
        raise IntegrationError("Google returned no ID token.", 400)
    claims = _b64json(parts[1])
    aud = claims.get("aud")
    audiences = aud if isinstance(aud, list) else [aud]
    if claims.get("iss") not in settings.google_userinfo_issuers:
        raise IntegrationError("Unexpected ID token issuer.", 400)
    if settings.google_client_id not in audiences:
        raise IntegrationError("ID token is for another application.", 400)
    if float(claims.get("exp") or 0) < time.time() - 60:
        raise IntegrationError("ID token has expired.", 400)
    if not nonce or claims.get("nonce") != nonce:
        raise IntegrationError("ID token nonce does not match.", 400)
    if claims.get("email_verified") not in (True, "true"):
        raise IntegrationError("Google has not verified this email address.", 400)
    return claims


def _google_user(
    claims: dict[str, Any], settings: Settings, ref: tuple[str, str] = ("", "")
) -> tuple[str, list[Email]] | str:
    """Find or create the account: (cookie, emails to send) or an error code.

    Addresses in ADMIN_EMAILS join the pilot workspace; anyone else new starts a free trial (when
    TRIAL_REVIEWS > 0)."""
    email = normalize_email(str(claims.get("email") or ""))
    sub = str(claims.get("sub") or "")[:64]
    if not email or not sub:
        return "google_failed"
    with system_session() as db:
        from sqlalchemy import select

        user = db.scalar(select(User).where(User.google_sub == sub)) or find_user(db, email)
        mail: list[Email] = []
        if user is None and is_admin_email(email, settings):
            user = _admin_user(db, email, str(claims.get("name") or ""))
        elif user is None and settings.trial_reviews > 0:
            user = create_trial(db, email, name=str(claims.get("name") or "")[:200])
            db.flush()
            mail += new_trial_emails(user)
            mail += attribute(db, user.workspace_id, ref[0], ref[1] or "link")
        elif user is not None and ref[0]:
            mail += attribute_late(db, user.workspace_id, ref[0])
        if user is None:
            db.commit()
            return "no_account"
        if not can_sign_in(db, user):
            db.commit()
            return "account_disabled"
        if user.google_sub is None:
            user.google_sub = sub
        elif user.google_sub != sub:
            db.commit()
            return "google_mismatch"
        if not user.name and claims.get("name"):
            user.name = str(claims["name"])[:200]
        token = create_session(db, user.workspace_id, "google", user.id)
        welcome = welcome_email(db, user, settings)
        db.commit()
        return token, ([welcome] if welcome else []) + mail


@router.get("/google/callback", include_in_schema=False)
def google_callback(
    request: Request,
    background: BackgroundTasks,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    settings = get_settings()

    def fail(reason: str) -> RedirectResponse:
        response = RedirectResponse(_frontend(f"/login?error={reason}", settings), 303)
        response.delete_cookie(LOGIN_BINDING_COOKIE, path="/api/auth/google")
        return response

    if error or not code:
        return fail("google_cancelled")
    try:
        payload = consume_oauth_state(
            state or "", "google_login", binding=request.cookies.get(LOGIN_BINDING_COOKIE) or ""
        )
        claims = google_identity(code, payload["verifier"], payload["nonce"], settings)
    except IntegrationError as exc:
        log.warning("Google sign-in failed: %s", exc.user_message)
        if "payload" in locals() and payload.get("audience") == "partner":
            return _partner_redirect(None, "google_failed", settings)
        return fail("google_failed")
    if payload.get("audience") == "partner":
        from app.partners import google_sign_in

        outcome = google_sign_in(claims, payload)
        if isinstance(outcome, str):
            return _partner_redirect(None, outcome, settings, payload.get("mode") == "signup")
        partner_token, partner_mail = outcome
        if partner_mail:
            background.add_task(send_all, partner_mail)
        return _partner_redirect(partner_token, None, settings)
    result = _google_user(claims, settings, _referral(payload.get("ref"), request))
    if isinstance(result, str):
        return fail(result)
    token, mail = result
    if mail:
        background.add_task(send_all, mail)
    response = RedirectResponse(_frontend(_safe_next(payload.get("next")), settings), 303)
    response.delete_cookie(LOGIN_BINDING_COOKIE, path="/api/auth/google")
    _set_session_cookie(response, token, settings)
    return response


def _partner_redirect(
    token: str | None, error: str | None, settings: Settings, signup: bool = False
) -> RedirectResponse:
    """The end of a partner's Google sign-in: their dashboard, or the sign-in page with an error."""
    from app.partners import partner_cookie_name, portal_url

    target = (
        portal_url() if token else portal_url(f"/{'join' if signup else 'login'}?error={error}")
    )
    response = RedirectResponse(target, 303)
    response.delete_cookie(LOGIN_BINDING_COOKIE, path="/api/auth/google")
    if token:
        response.set_cookie(
            partner_cookie_name(settings),
            token,
            max_age=settings.session_days * 86400,
            httponly=True,
            secure=_secure(settings),
            samesite="lax",
            path="/",
        )
    return response
