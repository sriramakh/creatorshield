"""Caegis Club partner programme: partner accounts, referral credit, commission and statements.

How an account is credited to a partner
* A partner link (caegis.club/r/CODE, app.api.partner_routes) sets the ``cg_ref`` cookie on the
  parent domain for PARTNER_COOKIE_DAYS. A later click on another partner's link replaces it, so the
  last link wins. A typed code (sign-up form, ``?ref=`` links) does the same.
* The account is credited when it is created: a free trial (Google or emailed link) or a Paddle
  checkout carrying the code. Accounts created by a Razorpay payment (which cannot carry it) are
  credited at a sign-in within PARTNER_LATE_ATTRIBUTION_DAYS when the browser has the cookie, and
  their earlier payments are counted then. The administrator can also credit an account by hand.
* Once credited, an account never moves to another partner, and partners can't credit themselves.

Commission
Each payment by a credited account becomes a PartnerCommission row with its net amount (after tax
and payment fees). When a month ends, close_months() sets each row's rate (the tier reached that
month during an account's first months, then the tail rate; agency plans have their own rate) and
writes one statement per currency. Statements under the minimum payout carry over. A statement is
due PARTNER_PAYOUT_DELAY_DAYS after its month ends; the owner pays by hand and marks it paid.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.accounts import normalize_email, token_hash
from app.config import Settings, get_settings
from app.models import (
    BillingEvent,
    BillingSubscription,
    Partner,
    PartnerClick,
    PartnerCommission,
    PartnerSession,
    PartnerStatement,
    Referral,
    User,
    Workspace,
)
from app.notify import Email, owner_emails
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session

log = logging.getLogger(__name__)

CODE_RE = re.compile(r"^[A-Z0-9]{4,20}$")
REF_COOKIE = "cg_ref"
PARTNER_COOKIE_SECURE = "__Host-cs_partner"
PARTNER_COOKIE_PLAIN = "cs_partner"
TIER_NAMES = ("Club Member", "Club Gold", "Club Elite")
UNPAID_PLANS = frozenset({"trial", "manual", "pilot"})
COUNTRIES = frozenset({"IN", "US", "GB", "OTHER"})
PAYOUT_METHODS = frozenset({"bank_transfer", "upi", "paypal", "wise", "other"})
_LINK_KEY = "creatorshield:partner-link:"
LINK_PREFIX = "pl."
_SYMBOLS = {"INR": "₹", "USD": "$", "GBP": "£", "EUR": "€"}
_RZP_PAID = frozenset(
    {"subscription.activated", "subscription.charged", "subscription.resumed", "payment.captured"}
)


def now() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------- small helpers


def normalize_code(value: str | None) -> str:
    code = (value or "").strip().upper()
    return code if CODE_RE.match(code) else ""


def mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:2]}•••@{domain}" if domain else "•••"


def money(minor: int, currency: str) -> str:
    sign = "-" if minor < 0 else ""
    value = f"{abs(minor) / 100:,.2f}"
    symbol = _SYMBOLS.get(currency)
    return f"{sign}{symbol}{value}" if symbol else f"{sign}{value} {currency}"


def month_of(moment: datetime | date) -> date:
    return date(moment.year, moment.month, 1)


def next_month(month: date) -> date:
    return date(month.year + (month.month == 12), month.month % 12 + 1, 1)


def _month_bounds(month: date) -> tuple[datetime, datetime]:
    nxt = next_month(month)
    return (
        datetime(month.year, month.month, 1, tzinfo=UTC),
        datetime(nxt.year, nxt.month, 1, tzinfo=UTC),
    )


def month_label(month: date) -> str:
    return month.strftime("%B %Y")


def account_month(first_paid: datetime, paid_at: datetime) -> int:
    """1 for the first paid month. A few days' slack keeps renewals in the month they belong to."""
    days = (paid_at - first_paid).days + 3
    return max(1, int(days // 30.4375) + 1)


def tier_for(paying: int, settings: Settings | None = None) -> tuple[int, int]:
    """(tier index, rate in basis points) for this many paying accounts; (-1, 0) below the first."""
    settings = settings or get_settings()
    index, rate = -1, 0
    for i, (needed, bps) in enumerate(sorted(settings.partner_tiers)):
        if paying >= needed:
            index, rate = i, bps
    return index, rate


def tier_name(index: int) -> str:
    if index < 0:
        return ""
    return TIER_NAMES[index] if index < len(TIER_NAMES) else f"Tier {index + 1}"


def cookie_domain(settings: Settings | None = None) -> str | None:
    """The referral cookie's domain: the app host's parent (app.caegis.club -> caegis.club)."""
    settings = settings or get_settings()
    if settings.partner_cookie_domain is not None:
        return settings.partner_cookie_domain or None
    host = urlsplit(settings.frontend_url).hostname or ""
    if host.count(".") < 2 or host.replace(".", "").isdigit():
        return None
    return host.split(".", 1)[1]


def partner_cookie_name(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    secure = settings.frontend_url.startswith("https://")
    return PARTNER_COOKIE_SECURE if secure else PARTNER_COOKIE_PLAIN


def share_link(code: str, settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return f"{settings.site_url.rstrip('/')}/r/{code}"


def portal_url(path: str = "", settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    return f"{settings.frontend_url.rstrip('/')}/partner{path}"


def _rate_pct(bps: int) -> str:
    return f"{bps / 100:g}%"


# ------------------------------------------------------------------------------- partner accounts


def find_partner(db: Session, email: str) -> Partner | None:
    return db.scalar(select(Partner).where(Partner.email == email)) if email else None


def partner_for_code(db: Session, code: str | None) -> Partner | None:
    code = normalize_code(code)
    if not code:
        return None
    partner = db.scalar(select(Partner).where(Partner.code == code))
    return partner if partner is not None and partner.status == "active" else None


def new_code(db: Session, name: str, email: str) -> str:
    base = re.sub(r"[^A-Z0-9]", "", (name or email.split("@")[0]).upper())[:8]
    if len(base) < 3:
        base = (base + "CLUB")[:6]
    for _ in range(30):
        code = f"{base}{secrets.randbelow(9000) + 1000}"
        if db.scalar(select(Partner.id).where(Partner.code == code)) is None:
            return code
    return secrets.token_hex(5).upper()


def clean_signup(fields: dict[str, Any]) -> dict[str, str]:
    country = str(fields.get("country") or "").upper()
    return {
        "name": str(fields.get("name") or "").strip()[:200],
        "company": str(fields.get("company") or "").strip()[:200],
        "country": country if country in COUNTRIES else "OTHER",
        "audience": str(fields.get("audience") or "").strip()[:2000],
    }


def create_partner(
    db: Session, email: str, fields: dict[str, Any], *, google_sub: str | None = None
) -> tuple[Partner, list[Email]]:
    """A new active partner with a code, plus the welcome and owner emails."""
    data = clean_signup(fields)
    partner = Partner(
        email=email,
        name=data["name"],
        company=data["company"],
        country=data["country"][:2] if data["country"] != "OTHER" else "",
        audience=data["audience"],
        code=new_code(db, data["name"], email),
        status="active",
        google_sub=google_sub,
        terms_accepted_at=now(),
    )
    db.add(partner)
    db.flush()
    return partner, [welcome_email(partner)] + owner_emails(
        f"New partner: {partner.name or email} ({partner.company or 'no company given'})",
        f"{partner.name} <{email}> joined Caegis Club.\nCompany or channel: {partner.company}\n"
        f"Country: {partner.country or 'other'}\nCode: {partner.code}\n"
        f"How they'll share Caegis: {partner.audience or '—'}\n\n"
        "Their link works straight away. Suspend them from the admin page if needed.",
        "owner_new_partner",
    )


def welcome_email(partner: Partner) -> Email:
    settings = get_settings()
    first = (partner.name or "").split(" ")[0]
    tiers = ", ".join(
        f"{_rate_pct(bps)} from {need} paying account{'s' if need != 1 else ''}"
        for need, bps in sorted(settings.partner_tiers)
    )
    return Email(
        to=partner.email,
        subject="Welcome to Caegis Club",
        text="\n\n".join(
            [
                f"Hi {first}," if first else "Hi,",
                "Your Caegis Club partner account is ready.",
                f"Your link: {share_link(partner.code)}\nYour code: {partner.code}",
                "Share the link, or ask creators to enter your code when they sign up. Accounts "
                "that start through it are credited to you, and you earn a share of every payment: "
                f"{tiers} during each account's first {settings.partner_first_months} months, "
                f"then {_rate_pct(settings.partner_tail_bps)} for as long as it pays.",
                "Your dashboard shows clicks, sign-ups, payments and your monthly statements. "
                "Please add your payout details there before your first payout.",
                "One rule matters most: label your posts as paid partnerships (for example #ad). "
                "Questions? Just reply to this email.",
            ]
        ),
        kind="partner_welcome",
        action_url=portal_url(),
        action_label="Open your partner dashboard",
    )


# ------------------------------------------------------------------------------- partner sign-in


def issue_link(email: str, mode: str, fields: dict[str, Any] | None = None) -> str:
    """A single-use partner sign-in or sign-up link, kept in Redis (only the token's hash)."""
    from app.jobs import get_redis

    settings = get_settings()
    token = LINK_PREFIX + secrets.token_urlsafe(32)
    value = json.dumps({"email": email, "mode": mode, "fields": fields or {}})
    get_redis().set(_LINK_KEY + token_hash(token), value, ex=settings.login_link_minutes * 60)
    return token


def consume_link(token: str) -> dict[str, Any] | None:
    from app.jobs import get_redis

    if not token.startswith(LINK_PREFIX) or len(token) > 200:
        return None
    raw = get_redis().getdel(_LINK_KEY + token_hash(token))
    if raw is None:
        return None
    value = json.loads(raw.decode() if isinstance(raw, bytes) else str(raw))
    return value if isinstance(value, dict) else None


def link_url(token: str, settings: Settings | None = None) -> str:
    return portal_url(f"/verify#token={token}", settings)


def create_partner_session(db: Session, partner: Partner) -> str:
    token = secrets.token_urlsafe(32)
    at = now()
    db.add(
        PartnerSession(
            token_hash=token_hash(token),
            expires_at=at + timedelta(days=get_settings().session_days),
            last_seen_at=at,
            partner_id=partner.id,
        )
    )
    partner.last_login_at = at
    return token


def resolve_partner(db: Session, token: str | None) -> Partner | None:
    if not token or len(token) > 200:
        return None
    row = db.get(PartnerSession, token_hash(token))
    at = now()
    if row is None or row.expires_at <= at:
        return None
    partner = db.get(Partner, row.partner_id)
    if partner is None or partner.status != "active":
        return None
    if (at - row.last_seen_at).total_seconds() > 600:
        row.last_seen_at = at
        row.expires_at = at + timedelta(days=get_settings().session_days)
    return partner


def end_partner_session(db: Session, token: str) -> None:
    db.execute(delete(PartnerSession).where(PartnerSession.token_hash == token_hash(token)))


def end_partner_sessions(db: Session, partner_id: uuid.UUID) -> None:
    db.execute(delete(PartnerSession).where(PartnerSession.partner_id == partner_id))


def google_sign_in(
    claims: dict[str, Any], payload: dict[str, Any]
) -> tuple[str, list[Email]] | str:
    """Google sign-in for the partner portal: (session cookie, emails) or an error code.

    ``payload`` is the OAuth state: mode "signup" carries the sign-up form, "login" signs in an
    existing partner only.
    """
    email = normalize_email(str(claims.get("email") or ""))
    sub = str(claims.get("sub") or "")[:64]
    if not email or not sub:
        return "google_failed"
    with system_session() as db:
        partner = db.scalar(select(Partner).where(Partner.google_sub == sub)) or find_partner(
            db, email
        )
        mail: list[Email] = []
        if partner is None:
            fields = payload.get("fields") if isinstance(payload.get("fields"), dict) else None
            if payload.get("mode") != "signup" or not fields:
                db.commit()
                return "no_partner"
            fields = {**fields, "name": fields.get("name") or str(claims.get("name") or "")}
            partner, mail = create_partner(db, email, fields, google_sub=sub)
        if partner.status != "active":
            db.commit()
            return "partner_suspended"
        if partner.google_sub is None:
            partner.google_sub = sub
        elif partner.google_sub != sub:
            db.commit()
            return "google_mismatch"
        token = create_partner_session(db, partner)
        db.commit()
        return token, mail


# ------------------------------------------------------------------------------- clicks


def record_click(db: Session, partner: Partner, visitor: str) -> None:
    """One count per visitor per day. ``visitor`` is already an anonymous hash."""
    db.execute(
        pg_insert(PartnerClick)
        .values(id=uuid.uuid4(), partner_id=partner.id, day=now().date(), visitor=visitor[:64])
        .on_conflict_do_nothing()
    )


# ------------------------------------------------------------------------------- referral credit


def attribute(
    db: Session, workspace_id: uuid.UUID | None, code: str | None, source: str
) -> list[Email]:
    """Credit the account to the partner with ``code`` unless it already has a partner.

    Returns the partner's notification (empty when nothing was credited).
    """
    if workspace_id is None or workspace_id == DEFAULT_WORKSPACE_ID:
        return []
    partner = partner_for_code(db, code)
    if partner is None or db.get(Referral, workspace_id) is not None:
        return []
    emails = set(db.scalars(select(User.email).where(User.workspace_id == workspace_id)).all())
    if partner.email in emails:
        return []  # no self-referrals
    inserted = db.execute(
        pg_insert(Referral)
        .values(workspace_id=workspace_id, partner_id=partner.id, source=source, created_at=now())
        .on_conflict_do_nothing(index_elements=["workspace_id"])
        .returning(Referral.workspace_id)
    ).scalar()
    if inserted is None:
        return []
    db.flush()
    ws = db.get(Workspace, workspace_id)
    who = mask_email(min(emails) if emails else "")
    what = (
        "started a free trial"
        if ws is not None and ws.plan == "trial"
        else "signed up for a paid plan"
    )
    return [
        Email(
            to=partner.email,
            subject="New sign-up through your Caegis Club link",
            text=(
                f"{who} {what} through your link or code. You'll earn commission from their "
                "payments, and you can follow them on your partner dashboard."
            ),
            kind="partner_new_referral",
            action_url=portal_url(),
            action_label="Open your dashboard",
        )
    ]


def attribute_late(db: Session, workspace_id: uuid.UUID, code: str | None) -> list[Email]:
    """Credit a recently created account at sign-in (accounts made by a Razorpay payment)."""
    if not normalize_code(code):
        return []
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        return []
    window = timedelta(days=get_settings().partner_late_attribution_days)
    if now() - ws.created_at > window:
        return []
    mail = attribute(db, workspace_id, code, "signin")
    if mail:
        mail += backfill_payments(db, workspace_id)
    return mail


def backfill_payments(db: Session, workspace_id: uuid.UUID) -> list[Email]:
    """Count an account's payments from before it was credited (stored webhook deliveries)."""
    subs = db.scalars(
        select(BillingSubscription).where(BillingSubscription.workspace_id == workspace_id)
    ).all()
    ids = {s.id for s in subs} | {s.last_payment_id for s in subs if s.last_payment_id}
    if not ids:
        return []
    ws = db.get(Workspace, workspace_id)
    since = (ws.created_at if ws else now()) - timedelta(days=2)
    events = db.scalars(
        select(BillingEvent)
        .where(BillingEvent.received_at >= since, BillingEvent.processed_at.is_not(None))
        .order_by(BillingEvent.received_at)
    ).all()
    mail: list[Email] = []
    for ev in events:
        payload = ev.payload or {}
        if "event_type" in payload:  # Paddle
            data = _dict(payload.get("data"))
            if ev.event == "transaction.completed" and data.get("subscription_id") in ids:
                mail += paddle_transaction(db, data, attribute_code=False)
        elif ev.event in _RZP_PAID:
            inner = _dict(payload.get("payload"))
            sub = _rzp_entity(inner, "subscription")
            pay = _rzp_entity(inner, "payment")
            if sub.get("id") in ids or pay.get("id") in ids:
                mail += razorpay_event(db, ev.event, payload)
    return mail


# ------------------------------------------------------------------------------- payments


def record_payment(
    db: Session,
    *,
    workspace_id: uuid.UUID | None,
    reference: str,
    kind: str,
    paid_at: datetime,
    currency: str,
    gross: int,
    net: int,
    original: str = "",
) -> list[Email]:
    """Store one payment or refund of a credited account (once per reference)."""
    ref = db.get(Referral, workspace_id) if workspace_id else None
    if ref is None or not currency:
        return []
    if db.scalar(select(PartnerCommission.id).where(PartnerCommission.reference == reference)):
        return []
    ws = db.get(Workspace, workspace_id)
    first_payment = False
    if kind == "refund":
        orig = db.scalar(select(PartnerCommission).where(PartnerCommission.reference == original))
        month_no = orig.account_month if orig else 1
    else:
        if ref.first_paid_at is None or paid_at < ref.first_paid_at:
            first_payment = ref.first_paid_at is None
            ref.first_paid_at = paid_at
        month_no = account_month(ref.first_paid_at, paid_at)
    month = month_of(paid_at)
    closed = db.scalar(
        select(PartnerStatement.id).where(
            PartnerStatement.partner_id == ref.partner_id,
            PartnerStatement.month >= month,
            PartnerStatement.currency == currency.upper(),
        )
    )
    if closed is not None:
        month = month_of(now())  # that month's statement is out: count it in the current month
    db.execute(
        pg_insert(PartnerCommission)
        .values(
            id=uuid.uuid4(),
            created_at=now(),
            partner_id=ref.partner_id,
            workspace_id=workspace_id,
            reference=reference[:100],
            original=original[:100],
            kind=kind,
            paid_at=paid_at,
            month=month,
            currency=currency.upper()[:3],
            gross_minor=gross,
            net_minor=net,
            account_month=month_no,
            agency=bool(ws is not None and ws.kind == "agency"),
        )
        .on_conflict_do_nothing(index_elements=["reference"])
    )
    db.flush()
    if not first_payment:
        return []
    partner = db.get(Partner, ref.partner_id)
    users = db.scalars(select(User.email).where(User.workspace_id == workspace_id)).all()
    if partner is None:
        return []
    return [
        Email(
            to=partner.email,
            subject="A creator you referred just paid",
            text=(
                f"{mask_email(min(users) if users else '')} made their first payment. Your "
                f"commission on it appears on your {month_label(month)} statement, which is "
                "ready after the month ends."
            ),
            kind="partner_first_payment",
            action_url=portal_url(),
            action_label="Open your dashboard",
        )
    ]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _rzp_entity(inner: dict[str, Any], name: str) -> dict[str, Any]:
    wrapper = inner.get(name)
    entity = wrapper.get("entity") if isinstance(wrapper, dict) else None
    return entity if isinstance(entity, dict) else {}


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC) if value else None
    except (TypeError, ValueError, OSError):
        return None


def _iso(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def net_of(gross: int, currency: str, fee: int | None, tax: int | None = None) -> int:
    """What we keep from a payment: without tax (Indian prices include GST) and processing fees."""
    settings = get_settings()
    if tax is None:
        pct = settings.partner_inr_tax_percent if currency.upper() == "INR" else 0.0
        tax = round(gross * pct / (100 + pct)) if pct else 0
    if fee is None:
        fee = round(gross * settings.partner_fee_estimate_percent.get(currency.upper(), 0.0) / 100)
    return max(0, gross - tax - fee)


def _refund_net(db: Session, original: str, amount: int, currency: str) -> tuple[Any, int] | None:
    orig = db.scalar(select(PartnerCommission).where(PartnerCommission.reference == original))
    if orig is None:
        return None
    share = orig.net_minor / orig.gross_minor if orig.gross_minor else 0
    return orig.workspace_id, -round(amount * share)


def razorpay_event(db: Session, event: str, payload: dict[str, Any]) -> list[Email]:
    """Commission bookkeeping for one Razorpay delivery (after app.billing.razorpay applied it)."""
    inner = _dict(payload.get("payload"))
    if event in _RZP_PAID:
        pay = _rzp_entity(inner, "payment")
        sub = _rzp_entity(inner, "subscription")
        pay_id = str(pay.get("id") or "")
        if not pay_id or int(pay.get("amount") or 0) <= 0:
            return []
        rec = None
        if sub.get("id") or pay.get("subscription_id"):
            rec = db.get(BillingSubscription, str(sub.get("id") or pay.get("subscription_id")))
        rec = rec or db.get(BillingSubscription, pay_id)
        if rec is None or rec.workspace_id is None:
            return []
        gross = int(pay["amount"])
        currency = str(pay.get("currency") or "INR")
        return record_payment(
            db,
            workspace_id=rec.workspace_id,
            reference=f"razorpay:{pay_id}",
            kind="payment",
            paid_at=_ts(pay.get("created_at")) or now(),
            currency=currency,
            gross=gross,
            net=net_of(gross, currency, _int(pay.get("fee"))),
        )
    if event in {"refund.processed", "refund.created"}:
        refund = _rzp_entity(inner, "refund")
        pay = _rzp_entity(inner, "payment")
        pay_id = str(refund.get("payment_id") or pay.get("id") or "")
        amount = int(refund.get("amount") or 0)
        currency = str(refund.get("currency") or pay.get("currency") or "INR")
        found = _refund_net(db, f"razorpay:{pay_id}", amount, currency)
        if not refund.get("id") or found is None:
            return []
        workspace_id, net = found
        return record_payment(
            db,
            workspace_id=workspace_id,
            reference=f"razorpay:{refund['id']}",
            kind="refund",
            paid_at=_ts(refund.get("created_at")) or now(),
            currency=currency,
            gross=-amount,
            net=net,
            original=f"razorpay:{pay_id}",
        )
    return []


def _paddle_workspace(db: Session, data: dict[str, Any]) -> uuid.UUID | None:
    sub_id = str(data.get("subscription_id") or "")
    rec = db.get(BillingSubscription, sub_id) if sub_id else None
    return rec.workspace_id if rec is not None else None


def paddle_transaction(
    db: Session, data: dict[str, Any], *, attribute_code: bool = True
) -> list[Email]:
    """A completed Paddle transaction: credit the account to the code from checkout (custom data,
    while the account is new), then count the payment."""
    txn_id = str(data.get("id") or "")
    workspace_id = _paddle_workspace(db, data)
    if not txn_id or workspace_id is None:
        return []
    mail: list[Email] = []
    custom = _dict(data.get("custom_data"))
    if attribute_code and custom.get("ref"):
        ws = db.get(Workspace, workspace_id)
        window = timedelta(days=get_settings().partner_late_attribution_days)
        if ws is not None and now() - ws.created_at <= window:
            mail += attribute(db, workspace_id, str(custom.get("ref")), "checkout")
    details = _dict(data.get("details"))
    totals = _dict(details.get("totals"))
    currency = str(totals.get("currency_code") or data.get("currency_code") or "")
    gross = _int(totals.get("total")) or 0
    if gross <= 0 or not currency:
        return mail
    net = net_of(gross, currency, _int(totals.get("fee")), _int(totals.get("tax")) or 0)
    return mail + record_payment(
        db,
        workspace_id=workspace_id,
        reference=f"paddle:{txn_id}",
        kind="payment",
        paid_at=_iso(data.get("billed_at")) or _iso(data.get("created_at")) or now(),
        currency=currency,
        gross=gross,
        net=net,
    )


def paddle_adjustment(db: Session, data: dict[str, Any]) -> list[Email]:
    """An approved Paddle refund or chargeback comes off the partner's next statement."""
    if data.get("status") != "approved" or data.get("action") not in {"refund", "chargeback"}:
        return []
    adj_id = str(data.get("id") or "")
    txn_id = str(data.get("transaction_id") or "")
    totals = _dict(data.get("totals"))
    amount = abs(_int(totals.get("total")) or 0)
    currency = str(totals.get("currency_code") or data.get("currency_code") or "")
    found = _refund_net(db, f"paddle:{txn_id}", amount, currency)
    if not adj_id or found is None or amount == 0:
        return []
    workspace_id, net = found
    return record_payment(
        db,
        workspace_id=workspace_id,
        reference=f"paddle:{adj_id}",
        kind="refund",
        paid_at=_iso(data.get("created_at")) or now(),
        currency=currency,
        gross=-amount,
        net=net,
        original=f"paddle:{txn_id}",
    )


def on_billing_event(
    db: Session, provider: str, event: str, payload: dict[str, Any]
) -> list[Email]:
    """Called for every processed billing delivery. Never lets a partner problem fail billing."""
    try:
        with db.begin_nested():
            if provider == "razorpay":
                return razorpay_event(db, event, payload)
            data = _dict(payload.get("data"))
            if event == "transaction.completed":
                return paddle_transaction(db, data)
            if event in {"adjustment.created", "adjustment.updated"}:
                return paddle_adjustment(db, data)
            return []
    except Exception:
        log.exception("partner bookkeeping failed for %s %s", provider, event)
        return []


def record_manual_payment(
    db: Session,
    workspace_id: uuid.UUID,
    *,
    currency: str,
    net: int,
    paid_on: date,
    reference: str,
) -> None:
    """An invoice paid outside Razorpay and Paddle (agency plans), entered on the admin page."""
    paid_at = datetime(paid_on.year, paid_on.month, paid_on.day, 12, tzinfo=UTC)
    record_payment(
        db,
        workspace_id=workspace_id,
        reference=f"manual:{reference}",
        kind="payment",
        paid_at=paid_at,
        currency=currency,
        gross=net,
        net=net,
    )


# ------------------------------------------------------------------------- tiers and statements


def paying_accounts(db: Session, partner_id: uuid.UUID, month: date) -> int:
    """Referred accounts that paid for the month.

    An agency counts as many accounts as its payment buys creator plans.
    """
    settings = get_settings()
    start, end = _month_bounds(month)
    refs = db.scalars(
        select(Referral).where(
            Referral.partner_id == partner_id,
            Referral.first_paid_at.is_not(None),
            Referral.first_paid_at < end,
        )
    ).all()
    paid = {
        row[0]: (row[1], int(row[2] or 0))
        for row in db.execute(
            select(
                PartnerCommission.workspace_id,
                PartnerCommission.currency,
                func.sum(PartnerCommission.gross_minor),
            )
            .where(
                PartnerCommission.partner_id == partner_id,
                PartnerCommission.kind != "refund",
                PartnerCommission.paid_at >= start,
                PartnerCommission.paid_at < end,
            )
            .group_by(PartnerCommission.workspace_id, PartnerCommission.currency)
        ).all()
    }
    count = 0
    for ref in refs:
        ws = db.get(Workspace, ref.workspace_id)
        if ws is None:
            continue
        if ref.workspace_id in paid:
            currency, gross = paid[ref.workspace_id]
            price = settings.partner_plan_prices.get(currency)
            count += max(1, round(gross / price)) if ws.kind == "agency" and price else 1
        elif (
            ws.plan not in UNPAID_PLANS
            and ws.status != "suspended"
            and ws.paid_until is not None
            and ws.paid_until >= start
        ):
            count += 1
    return count


def _rate(db: Session, row: PartnerCommission, tier_bps: int) -> int:
    settings = get_settings()
    if row.kind == "refund" and row.original:
        orig = db.scalar(
            select(PartnerCommission).where(PartnerCommission.reference == row.original)
        )
        if orig is not None and orig.rate_bps is not None:
            return orig.rate_bps
    first_year = row.account_month <= settings.partner_first_months
    if row.agency:
        return settings.partner_agency_bps if first_year else settings.partner_tail_bps
    if not first_year:
        return settings.partner_tail_bps
    return tier_bps or sorted(settings.partner_tiers)[0][1]


def close_months(db: Session, at: datetime | None = None) -> list[Email]:
    """Write statements for every finished month that has unstatemented commission."""
    settings = get_settings()
    current = month_of(at or now())
    pending = db.execute(
        select(PartnerCommission.partner_id, PartnerCommission.month)
        .where(PartnerCommission.statement_id.is_(None), PartnerCommission.month < current)
        .distinct()
        .order_by(PartnerCommission.month)
    ).all()
    mail: list[Email] = []
    due_now: list[tuple[Partner, PartnerStatement]] = []
    for partner_id, month in pending:
        partner = db.get(Partner, partner_id)
        if partner is None:
            continue
        paying = paying_accounts(db, partner_id, month)
        _, tier_bps = tier_for(paying)
        rows = db.scalars(
            select(PartnerCommission)
            .where(
                PartnerCommission.partner_id == partner_id,
                PartnerCommission.month == month,
                PartnerCommission.statement_id.is_(None),
            )
            .order_by(PartnerCommission.kind != "payment", PartnerCommission.paid_at)
            .with_for_update()
        ).all()
        by_currency: dict[str, list[PartnerCommission]] = {}
        for row in rows:
            by_currency.setdefault(row.currency, []).append(row)
        for currency, group in sorted(by_currency.items()):
            for row in group:
                row.rate_bps = _rate(db, row, tier_bps)
                row.commission_minor = round(row.net_minor * row.rate_bps / 10000)
                db.flush()
            earned = sum(int(r.commission_minor or 0) for r in group)
            carried = db.scalars(
                select(PartnerStatement).where(
                    PartnerStatement.partner_id == partner_id,
                    PartnerStatement.currency == currency,
                    PartnerStatement.status == "carried",
                )
            ).all()
            carried_in = sum(s.total_minor for s in carried)
            for s in carried:
                s.status = "rolled"
            total = earned + carried_in
            minimum = settings.partner_min_payout.get(currency, 0)
            due = total > 0 and total >= minimum
            statement = PartnerStatement(
                partner_id=partner_id,
                month=month,
                currency=currency,
                paying_accounts=paying,
                tier_bps=tier_bps,
                earned_minor=earned,
                carried_in_minor=carried_in,
                total_minor=total,
                status="due" if due else "carried",
                due_on=next_month(month) + timedelta(days=settings.partner_payout_delay_days - 1)
                if due
                else None,
                paid_reference="",
            )
            db.add(statement)
            db.flush()
            for row in group:
                row.statement_id = statement.id
            mail.append(_statement_email(partner, statement))
            if due:
                due_now.append((partner, statement))
    if due_now:
        lines = [
            f"- {p.name or p.email} ({p.code}): {money(s.total_minor, s.currency)} for "
            f"{month_label(s.month)}, due {s.due_on.isoformat() if s.due_on else '—'}"
            for p, s in due_now
        ]
        mail += owner_emails(
            "Partner statements ready",
            "These partner payouts are now scheduled:\n"
            + "\n".join(lines)
            + "\n\nPay them by the due date and mark each one paid on the admin page.",
            "owner_partner_statements",
        )
    return mail


def _statement_email(partner: Partner, s: PartnerStatement) -> Email:
    settings = get_settings()
    parts = [
        f"Your Caegis Club statement for {month_label(s.month)} ({s.currency}).",
        f"Paying accounts: {s.paying_accounts}"
        + (
            f" (rate {_rate_pct(s.tier_bps)} for accounts in their first year)"
            if s.tier_bps
            else ""
        ),
        f"Commission this month: {money(s.earned_minor, s.currency)}",
    ]
    if s.carried_in_minor:
        parts.append(f"Carried from earlier months: {money(s.carried_in_minor, s.currency)}")
    if s.status == "due":
        parts.append(
            f"Total payable: {money(s.total_minor, s.currency)}, paid by "
            f"{s.due_on.strftime('%d %B %Y') if s.due_on else 'the due date'}."
        )
        if not partner.payout_details_enc:
            parts.append("Please add your payout details on your dashboard so we can pay you.")
    else:
        minimum = settings.partner_min_payout.get(s.currency, 0)
        parts.append(
            f"Balance {money(s.total_minor, s.currency)} is below the {money(minimum, s.currency)} "
            "minimum payout, so it rolls over to next month."
        )
    return Email(
        to=partner.email,
        subject=f"Your Caegis Club statement for {month_label(s.month)}",
        text="\n\n".join(parts),
        kind="partner_statement",
        action_url=portal_url(),
        action_label="See the details",
    )


def remind_owner(db: Session, at: datetime | None = None) -> list[Email]:
    """One reminder for each statement that reached its due date unpaid."""
    today = (at or now()).date()
    rows = db.scalars(
        select(PartnerStatement).where(
            PartnerStatement.status == "due",
            PartnerStatement.due_on <= today,
            PartnerStatement.owner_reminded_at.is_(None),
        )
    ).all()
    if not rows:
        return []
    lines = []
    for s in rows:
        p = db.get(Partner, s.partner_id)
        lines.append(
            f"- {p.name if p else '?'} ({p.code if p else '?'}): "
            f"{money(s.total_minor, s.currency)} "
            f"for {month_label(s.month)}"
            + ("" if p and p.payout_details_enc else " — no payout details yet")
        )
        s.owner_reminded_at = at or now()
    return owner_emails(
        "Partner payouts due today",
        "These partner payouts are due:\n"
        + "\n".join(lines)
        + "\n\nPayout details are on the admin page. Mark each one paid after the transfer.",
        "owner_partner_due",
    )


def mark_paid(db: Session, statement: PartnerStatement, reference: str) -> list[Email]:
    statement.status = "paid"
    statement.paid_at = now()
    statement.paid_reference = reference.strip()[:200]
    partner = db.get(Partner, statement.partner_id)
    if partner is None:
        return []
    return [
        Email(
            to=partner.email,
            subject="Your Caegis Club payout is on its way",
            text=(
                f"We've sent your payout of {money(statement.total_minor, statement.currency)} for "
                f"{month_label(statement.month)}."
                + (f"\n\nReference: {statement.paid_reference}" if statement.paid_reference else "")
                + "\n\nThank you for sharing Caegis."
            ),
            kind="partner_paid",
            action_url=portal_url(),
            action_label="Open your dashboard",
        )
    ]


def run_partner_maintenance(at: datetime | None = None) -> int:
    """From the maintenance loop: close finished months and remind the owner of due payouts."""
    from app.notify import send_all

    with system_session() as db:
        mail = close_months(db, at) + remind_owner(db, at)
        db.commit()
    send_all(mail)
    return len(mail)


# ------------------------------------------------------------------------------- dashboard


def referral_status(ws: Workspace | None, at: datetime) -> str:
    if ws is None:
        return "closed"
    if ws.status == "suspended":
        return "suspended"
    if ws.plan == "trial":
        return "trial"
    if ws.plan in UNPAID_PLANS and ws.kind != "agency":
        return "signed_up"
    if ws.paid_until is not None and ws.paid_until < at:
        return "ended"
    if ws.status in {"cancelled", "halted"}:
        return "cancelling"
    if ws.status == "past_due":
        return "payment_due"
    return "paying"


def payout_details(partner: Partner) -> dict[str, str]:
    from app.integrations.common import IntegrationError, decrypt_token

    def plain(value: str) -> str:
        if not value:
            return ""
        try:
            return decrypt_token(value)
        except IntegrationError:
            return ""

    return {
        "name": partner.payout_name,
        "method": partner.payout_method,
        "details": plain(partner.payout_details_enc),
        "tax_id": plain(partner.tax_id_enc),
    }


def dashboard(db: Session, partner: Partner) -> dict[str, Any]:
    from app.billing.razorpay import PLAN_LABELS

    settings = get_settings()
    at = now()
    month = month_of(at)
    refs = db.scalars(
        select(Referral)
        .where(Referral.partner_id == partner.id)
        .order_by(Referral.created_at.desc())
    ).all()
    commissions = db.scalars(
        select(PartnerCommission).where(PartnerCommission.partner_id == partner.id)
    ).all()
    earned: dict[uuid.UUID, dict[str, int]] = {}
    for c in commissions:
        if c.workspace_id is not None and c.commission_minor is not None:
            per = earned.setdefault(c.workspace_id, {})
            per[c.currency] = per.get(c.currency, 0) + c.commission_minor
    referrals = []
    paying_now = 0
    for ref in refs:
        ws = db.get(Workspace, ref.workspace_id)
        users = db.scalars(select(User.email).where(User.workspace_id == ref.workspace_id)).all()
        status = referral_status(ws, at)
        paying_now += status in {"paying", "cancelling", "payment_due"}
        referrals.append(
            {
                "id": str(ref.workspace_id)[:8],
                "email": mask_email(min(users) if users else ""),
                "signed_up": ref.created_at.isoformat(),
                "source": ref.source,
                "status": status,
                "plan": PLAN_LABELS.get(ws.plan, ws.plan) if ws else "",
                "agency": bool(ws and ws.kind == "agency"),
                "first_paid_at": ref.first_paid_at.isoformat() if ref.first_paid_at else None,
                "earned": [
                    {"currency": k, "minor": v}
                    for k, v in sorted(earned.get(ref.workspace_id, {}).items())
                ],
            }
        )
    paying_month = paying_accounts(db, partner.id, month)
    index, bps = tier_for(paying_month)
    tiers = sorted(settings.partner_tiers)
    upcoming = next(
        ((i, need, rate) for i, (need, rate) in enumerate(tiers) if i > max(index, 0)), None
    )
    estimate: dict[str, int] = {}
    for c in commissions:
        if c.statement_id is None and c.month <= month:
            rate = _rate(db, c, bps)
            estimate[c.currency] = estimate.get(c.currency, 0) + round(c.net_minor * rate / 10000)
    carried: dict[str, int] = {}
    statements = db.scalars(
        select(PartnerStatement)
        .where(PartnerStatement.partner_id == partner.id)
        .order_by(PartnerStatement.month.desc(), PartnerStatement.currency)
    ).all()
    for s in statements:
        if s.status == "carried":
            carried[s.currency] = carried.get(s.currency, 0) + s.total_minor
    since = at.date() - timedelta(days=30)
    clicks_total = db.scalar(
        select(func.count()).select_from(PartnerClick).where(PartnerClick.partner_id == partner.id)
    )
    clicks_30 = db.scalar(
        select(func.count())
        .select_from(PartnerClick)
        .where(PartnerClick.partner_id == partner.id, PartnerClick.day >= since)
    )
    details = payout_details(partner)
    return {
        "partner": {
            "name": partner.name,
            "email": partner.email,
            "company": partner.company,
            "country": partner.country,
            "code": partner.code,
            "created_at": partner.created_at.isoformat(),
            "code_editable": not refs,
        },
        "link": share_link(partner.code),
        "stats": {
            "clicks_30d": int(clicks_30 or 0),
            "clicks_total": int(clicks_total or 0),
            "signups": len(refs),
            "trials": sum(r["status"] == "trial" for r in referrals),
            "paying": paying_now,
            "paying_this_month": paying_month,
        },
        "tier": {
            "name": tier_name(index) or tier_name(0),
            "rate_bps": bps or tiers[0][1],
            "next": {
                "name": tier_name(upcoming[0]),
                "at": upcoming[1],
                "rate_bps": upcoming[2],
                "remaining": upcoming[1] - paying_month,
            }
            if upcoming
            else None,
        },
        "this_month": [{"currency": k, "minor": v} for k, v in sorted(estimate.items())],
        "carried": [{"currency": k, "minor": v} for k, v in sorted(carried.items())],
        "referrals": referrals,
        "statements": [
            {
                "id": str(s.id),
                "month": s.month.isoformat(),
                "currency": s.currency,
                "paying_accounts": s.paying_accounts,
                "tier_bps": s.tier_bps,
                "earned_minor": s.earned_minor,
                "carried_in_minor": s.carried_in_minor,
                "total_minor": s.total_minor,
                "status": s.status,
                "due_on": s.due_on.isoformat() if s.due_on else None,
                "paid_at": s.paid_at.isoformat() if s.paid_at else None,
                "paid_reference": s.paid_reference,
            }
            for s in statements
        ],
        "payout": {**details, "complete": bool(details["name"] and details["details"])},
        "terms": {
            "tiers": [
                {"name": tier_name(i), "at": need, "rate_bps": rate}
                for i, (need, rate) in enumerate(tiers)
            ],
            "tail_bps": settings.partner_tail_bps,
            "agency_bps": settings.partner_agency_bps,
            "first_months": settings.partner_first_months,
            "cookie_days": settings.partner_cookie_days,
            "payout_delay_days": settings.partner_payout_delay_days,
            "min_payout": [
                {"currency": k, "minor": v} for k, v in sorted(settings.partner_min_payout.items())
            ],
        },
    }
