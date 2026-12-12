"""Caegis Club partner portal API (/api/partners/*) and its admin endpoints (/api/admin/partner*).

Partners have their own accounts and session cookie, separate from customer sign-in: the portal is
public to the auth middleware (app.auth) and every route here checks the partner session itself.
Unsafe requests still have to come from the app's own origin (checked by the middleware).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import date, timedelta
from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.accounts import find_user, normalize_email
from app.api.auth_routes import LOGIN_BINDING_COOKIE, _client, _rate_limited, _secure
from app.api.billing import require_admin
from app.config import get_settings
from app.integrations.common import IntegrationError, create_oauth_state, encrypt_token, pkce_pair
from app.models import Partner, PartnerClick, PartnerStatement, Referral
from app.notify import Email, send_all
from app.partners import (
    COUNTRIES,
    PAYOUT_METHODS,
    REF_COOKIE,
    attribute,
    backfill_payments,
    clean_signup,
    consume_link,
    cookie_domain,
    create_partner,
    create_partner_session,
    dashboard,
    end_partner_session,
    end_partner_sessions,
    find_partner,
    issue_link,
    link_url,
    mark_paid,
    month_label,
    normalize_code,
    partner_cookie_name,
    partner_for_code,
    payout_details,
    portal_url,
    record_click,
    record_manual_payment,
    resolve_partner,
)
from app.tenancy import system_session

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/partners", tags=["partners"])
admin_router = APIRouter(prefix="/api/admin", tags=["admin"])


# ------------------------------------------------------------------------------- helpers


def _set_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        partner_cookie_name(settings),
        token,
        max_age=settings.session_days * 86400,
        httponly=True,
        secure=_secure(settings),
        samesite="lax",
        path="/",
    )


def _current(request: Request, db: Any) -> Partner:
    partner = resolve_partner(db, request.cookies.get(partner_cookie_name()))
    if partner is None:
        raise HTTPException(401, "Sign in to your partner account to continue.")
    return partner


def _limit(request: Request, email: str) -> None:
    settings = get_settings()
    if _rate_limited(f"partner-link:ip:{_client(request, settings)}", 10, 900) or _rate_limited(
        f"partner-link:to:{email}", 3, 900
    ):
        raise HTTPException(429, "Too many emails. Try again in 15 minutes.")


def _link_email(email: str, token: str, *, signup: bool) -> Email:
    minutes = get_settings().login_link_minutes
    if signup:
        return Email(
            to=email,
            subject="Confirm your Caegis Club partner account",
            text=(
                "Confirm your email to create your Caegis Club partner account. You'll get your "
                "referral link and code straight away.\n\n"
                f"The link works once and expires in {minutes} minutes. If you didn't ask for it, "
                "ignore this email and no account is created."
            ),
            kind="partner_signup_link",
            action_url=link_url(token),
            action_label="Create my partner account",
        )
    return Email(
        to=email,
        subject="Your Caegis Club sign-in link",
        text=(
            "Use the button below to sign in to your Caegis Club partner dashboard. The link works "
            f"once and expires in {minutes} minutes.\n\n"
            "If you didn't ask for it, ignore this email."
        ),
        kind="partner_login_link",
        action_url=link_url(token),
        action_label="Sign in",
    )


def _no_partner_email(email: str) -> Email:
    return Email(
        to=email,
        subject="Your Caegis Club sign-in request",
        text=(
            "Someone (we hope you) asked to sign in to Caegis Club with this address, but there's "
            "no partner account for it yet. Joining is free and takes a minute.\n\n"
            "Looking for your creator account instead? Sign in at app.caegis.club/login."
        ),
        kind="partner_no_account",
        action_url=portal_url("/join"),
        action_label="Become a partner",
    )


def _email_configured() -> None:
    if not get_settings().email_configured:
        raise HTTPException(404, "Email sign-in is not available.")


# ------------------------------------------------------------------------- sign-up and sign-in


@router.get("/options")
def options() -> dict[str, bool]:
    settings = get_settings()
    return {"google": settings.google_login_configured, "email": settings.email_configured}


class SignupRequest(BaseModel):
    email: str = Field(max_length=254)
    name: str = Field(min_length=1, max_length=200)
    company: str = Field(min_length=1, max_length=200)
    country: str = Field(max_length=8)
    audience: str = Field(default="", max_length=2000)
    terms: bool


@router.post("/signup")
def signup(body: SignupRequest, request: Request, background: BackgroundTasks) -> dict[str, bool]:
    """Answers the same whether or not the address already has a partner account."""
    _email_configured()
    email = normalize_email(body.email)
    if not email:
        raise HTTPException(422, "Enter a valid email address.")
    if not body.terms:
        raise HTTPException(422, "Please accept the partner terms to continue.")
    if body.country.upper() not in COUNTRIES:
        raise HTTPException(422, "Choose your country.")
    _limit(request, email)
    with system_session() as db:
        existing = find_partner(db, email)
    try:
        if existing is not None:
            message = _link_email(email, issue_link(email, "login"), signup=False)
        else:
            token = issue_link(email, "signup", clean_signup(body.model_dump()))
            message = _link_email(email, token, signup=True)
    except Exception:
        log.exception("could not issue a partner link")
        raise HTTPException(503, "Sign-up is unavailable right now. Try again shortly.") from None
    background.add_task(send_all, [message])
    return {"sent": True}


class LoginRequest(BaseModel):
    email: str = Field(max_length=254)


@router.post("/login")
def login(body: LoginRequest, request: Request, background: BackgroundTasks) -> dict[str, bool]:
    _email_configured()
    email = normalize_email(body.email)
    if not email:
        raise HTTPException(422, "Enter a valid email address.")
    _limit(request, email)
    with system_session() as db:
        partner = find_partner(db, email)
    if partner is None:
        background.add_task(send_all, [_no_partner_email(email)])
    elif partner.status == "active":
        try:
            token = issue_link(email, "login")
        except Exception:
            log.exception("could not issue a partner link")
            raise HTTPException(
                503, "Sign-in is unavailable right now. Try again shortly."
            ) from None
        background.add_task(send_all, [_link_email(email, token, signup=False)])
    return {"sent": True}


class VerifyRequest(BaseModel):
    token: str = Field(min_length=10, max_length=200)


@router.post("/verify")
def verify(body: VerifyRequest, response: Response, background: BackgroundTasks) -> dict[str, bool]:
    try:
        link = consume_link(body.token)
    except Exception:
        log.exception("could not read a partner link")
        raise HTTPException(503, "Sign-in is unavailable right now. Try again shortly.") from None
    refused = HTTPException(400, "This link has expired or was already used. Request a new one.")
    if link is None:
        raise refused
    email = normalize_email(str(link.get("email") or ""))
    mail: list[Email] = []
    with system_session() as db:
        partner = find_partner(db, email)
        if partner is None and link.get("mode") == "signup":
            partner, mail = create_partner(db, email, link.get("fields") or {})
        if partner is None or partner.status != "active":
            db.commit()
            raise refused
        token = create_partner_session(db, partner)
        db.commit()
    if mail:
        background.add_task(send_all, mail)
    _set_cookie(response, token)
    return {"ok": True}


@router.get("/google/start", include_in_schema=False)
def google_start(
    mode: Annotated[str, Query(max_length=10)] = "login",
    name: Annotated[str, Query(max_length=200)] = "",
    company: Annotated[str, Query(max_length=200)] = "",
    country: Annotated[str, Query(max_length=8)] = "",
    audience: Annotated[str, Query(max_length=2000)] = "",
) -> RedirectResponse:
    settings = get_settings()
    back = "/partner/join" if mode == "signup" else "/partner/login"
    if not settings.google_login_configured:
        return RedirectResponse(portal_url(back[8:] + "?error=google_unavailable"), 303)
    fields = None
    if mode == "signup":
        if not company.strip() or country.upper() not in COUNTRIES:
            return RedirectResponse(portal_url("/join?error=missing_fields"), 303)
        fields = clean_signup(
            {"name": name, "company": company, "country": country, "audience": audience}
        )
    verifier, challenge = pkce_pair()
    nonce = secrets.token_urlsafe(24)
    binding = secrets.token_urlsafe(24)
    state = create_oauth_state(
        "google_login",
        {
            "verifier": verifier,
            "nonce": nonce,
            "audience": "partner",
            "mode": "signup" if mode == "signup" else "login",
            "fields": fields,
        },
        binding=binding,
    )
    params = {
        "client_id": settings.google_client_id,
        "redirect_uri": settings.google_login_callback,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    response = RedirectResponse(f"{settings.google_auth_url}?{urlencode(params)}", 303)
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


@router.post("/logout")
def logout(request: Request, response: Response) -> dict[str, bool]:
    token = request.cookies.get(partner_cookie_name())
    if token:
        with system_session() as db:
            end_partner_session(db, token)
            db.commit()
    response.delete_cookie(partner_cookie_name(), path="/", secure=_secure(get_settings()))
    return {"ok": True}


# ------------------------------------------------------------------------------- dashboard


@router.get("/me")
def me(request: Request) -> dict[str, Any]:
    with system_session() as db:
        partner = _current(request, db)
        data = dashboard(db, partner)
        db.commit()
        return data


class PayoutChange(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    method: str = Field(max_length=32)
    details: str = Field(min_length=1, max_length=1000)
    tax_id: str = Field(default="", max_length=100)


@router.put("/me/payout")
def update_payout(body: PayoutChange, request: Request) -> dict[str, Any]:
    if body.method not in PAYOUT_METHODS:
        raise HTTPException(422, "Choose how you'd like to be paid.")
    with system_session() as db:
        partner = _current(request, db)
        try:
            partner.payout_details_enc = encrypt_token(body.details.strip())
            partner.tax_id_enc = encrypt_token(body.tax_id.strip()) if body.tax_id.strip() else ""
        except IntegrationError:
            raise HTTPException(
                503, "Payout details can't be saved right now. Email us instead."
            ) from None
        partner.payout_name = body.name.strip()
        partner.payout_method = body.method
        db.commit()
        return payout_details(partner)


class CodeChange(BaseModel):
    code: str = Field(max_length=40)


@router.put("/me/code")
def update_code(body: CodeChange, request: Request) -> dict[str, str]:
    code = normalize_code(body.code)
    if not code:
        raise HTTPException(422, "Use 4 to 20 letters and numbers, no spaces.")
    with system_session() as db:
        partner = _current(request, db)
        if code == partner.code:
            return {"code": code}
        has_referrals = db.scalar(
            select(Referral.workspace_id).where(Referral.partner_id == partner.id).limit(1)
        )
        if has_referrals is not None:
            raise HTTPException(409, "Your code can't change once accounts have signed up with it.")
        if db.scalar(select(Partner.id).where(Partner.code == code)) is not None:
            raise HTTPException(409, "That code is taken. Try another.")
        partner.code = code
        db.commit()
        return {"code": code}


# ------------------------------------------------------------------------------- referral links


@router.get("/r/{code}", include_in_schema=False)
def follow_link(code: str, request: Request) -> RedirectResponse:
    """A partner link: count the visit, keep the code for PARTNER_COOKIE_DAYS, go to the site."""
    settings = get_settings()
    clean = normalize_code(code)
    site = settings.site_url.rstrip("/")
    with system_session() as db:
        partner = partner_for_code(db, clean)
        if partner is None:
            db.commit()
            return RedirectResponse(f"{site}/", 302)
        salt = (
            settings.token_encryption_key.get_secret_value()
            if settings.token_encryption_key
            else ""
        )
        day = date.today().isoformat()
        agent = request.headers.get("user-agent", "")
        visitor = hashlib.sha256(
            f"{_client(request, settings)}|{agent}|{day}|{salt}".encode()
        ).hexdigest()
        record_click(db, partner, visitor)
        db.commit()
    response = RedirectResponse(f"{site}/?{urlencode({'ref': clean})}", 302)
    response.set_cookie(
        REF_COOKIE,
        clean,
        max_age=settings.partner_cookie_days * 86400,
        domain=cookie_domain(settings),
        secure=_secure(settings),
        httponly=False,  # the site's checkout script passes it to Paddle
        samesite="lax",
        path="/",
    )
    return response


# ------------------------------------------------------------------------------- admin


def _statement_row(db: Any, s: PartnerStatement) -> dict[str, Any]:
    p = db.get(Partner, s.partner_id)
    return {
        "id": str(s.id),
        "partner": {"id": str(p.id), "name": p.name, "email": p.email, "code": p.code}
        if p
        else None,
        "month": s.month.isoformat(),
        "month_label": month_label(s.month),
        "currency": s.currency,
        "paying_accounts": s.paying_accounts,
        "tier_bps": s.tier_bps,
        "earned_minor": s.earned_minor,
        "total_minor": s.total_minor,
        "status": s.status,
        "due_on": s.due_on.isoformat() if s.due_on else None,
        "paid_at": s.paid_at.isoformat() if s.paid_at else None,
        "paid_reference": s.paid_reference,
        "payout": payout_details(p) if p else None,
    }


@admin_router.get("/partners")
def admin_partners(request: Request) -> dict[str, Any]:
    require_admin(request)
    with system_session() as db:
        partners = db.scalars(select(Partner).order_by(Partner.created_at.desc())).all()
        clicks = dict(
            db.execute(
                select(PartnerClick.partner_id, func.count()).group_by(PartnerClick.partner_id)
            ).all()
        )
        signups = dict(
            db.execute(
                select(Referral.partner_id, func.count()).group_by(Referral.partner_id)
            ).all()
        )
        paying = dict(
            db.execute(
                select(Referral.partner_id, func.count())
                .where(Referral.first_paid_at.is_not(None))
                .group_by(Referral.partner_id)
            ).all()
        )
        statements = db.scalars(
            select(PartnerStatement)
            .where(PartnerStatement.status.in_(["due", "paid"]))
            .order_by(
                PartnerStatement.status, PartnerStatement.due_on, PartnerStatement.paid_at.desc()
            )
            .limit(200)
        ).all()
        out = {
            "partners": [
                {
                    "id": str(p.id),
                    "name": p.name,
                    "email": p.email,
                    "company": p.company,
                    "country": p.country,
                    "code": p.code,
                    "status": p.status,
                    "audience": p.audience,
                    "created_at": p.created_at.isoformat(),
                    "last_login_at": p.last_login_at.isoformat() if p.last_login_at else None,
                    "clicks": int(clicks.get(p.id, 0)),
                    "signups": int(signups.get(p.id, 0)),
                    "paid_accounts": int(paying.get(p.id, 0)),
                    "payout_complete": bool(p.payout_name and p.payout_details_enc),
                }
                for p in partners
            ],
            "statements": [_statement_row(db, s) for s in statements],
        }
        db.commit()
        return out


class PartnerChange(BaseModel):
    status: str = Field(pattern="^(active|suspended)$")


@admin_router.patch("/partners/{partner_id}")
def admin_update_partner(
    partner_id: uuid.UUID, body: PartnerChange, request: Request
) -> dict[str, str]:
    require_admin(request)
    with system_session() as db:
        partner = db.get(Partner, partner_id)
        if partner is None:
            raise HTTPException(404, "No such partner.")
        partner.status = body.status
        if body.status == "suspended":
            end_partner_sessions(db, partner.id)
        db.commit()
        return {"status": partner.status}


class MarkPaid(BaseModel):
    reference: str = Field(default="", max_length=200)


@admin_router.post("/partner-statements/{statement_id}/paid")
def admin_mark_paid(
    statement_id: uuid.UUID, body: MarkPaid, request: Request, background: BackgroundTasks
) -> dict[str, Any]:
    require_admin(request)
    with system_session() as db:
        statement = db.get(PartnerStatement, statement_id, with_for_update=True)
        if statement is None:
            raise HTTPException(404, "No such statement.")
        if statement.status != "due":
            raise HTTPException(409, "Only a due statement can be marked paid.")
        mail = mark_paid(db, statement, body.reference)
        row = _statement_row(db, statement)
        db.commit()
    background.add_task(send_all, mail)
    return row


class CreditAccount(BaseModel):
    account_email: str = Field(max_length=254)
    code: str = Field(max_length=40)


def _workspace_for(db: Any, email: str) -> uuid.UUID:
    user = find_user(db, normalize_email(email))
    if user is None:
        raise HTTPException(404, "No customer account uses that email.")
    return user.workspace_id


@admin_router.post("/partners/credit")
def admin_credit_account(
    body: CreditAccount, request: Request, background: BackgroundTasks
) -> dict[str, bool]:
    """Credit an account to a partner by hand (e.g. an agency they introduced)."""
    require_admin(request)
    with system_session() as db:
        workspace_id = _workspace_for(db, body.account_email)
        if db.get(Referral, workspace_id) is not None:
            raise HTTPException(409, "That account is already credited to a partner.")
        if partner_for_code(db, body.code) is None:
            raise HTTPException(404, "No active partner has that code.")
        mail = attribute(db, workspace_id, body.code, "admin")
        if not mail:
            raise HTTPException(
                409, "That account can't be credited to this partner (their own account?)."
            )
        mail += backfill_payments(db, workspace_id)
        db.commit()
    background.add_task(send_all, mail)
    return {"ok": True}


class ManualPayment(BaseModel):
    account_email: str = Field(max_length=254)
    currency: str = Field(pattern="^(INR|USD|GBP|EUR)$")
    amount: float = Field(gt=0, le=10_000_000)  # what we kept, after tax and fees, in major units
    paid_on: date
    reference: str = Field(min_length=1, max_length=80)


@admin_router.post("/partners/manual-payment")
def admin_manual_payment(
    body: ManualPayment, request: Request, background: BackgroundTasks
) -> dict[str, bool]:
    """An invoice paid outside Razorpay and Paddle (agency plans) by a credited account."""
    require_admin(request)
    if body.paid_on > date.today() + timedelta(days=1):
        raise HTTPException(422, "The payment date can't be in the future.")
    with system_session() as db:
        workspace_id = _workspace_for(db, body.account_email)
        if db.get(Referral, workspace_id) is None:
            raise HTTPException(409, "That account isn't credited to a partner.")
        record_manual_payment(
            db,
            workspace_id,
            currency=body.currency,
            net=round(body.amount * 100),
            paid_on=body.paid_on,
            reference=body.reference.strip(),
        )
        db.commit()
    return {"ok": True}
