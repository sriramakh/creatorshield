"""Paddle Billing webhooks: US and UK card payments (Paddle is the merchant of record).

India keeps Razorpay exactly as it is (``razorpay.py``).
This module mirrors that flow: a paid subscription finds or creates the payer's workspace by
email and opens it to the end of the paid period plus ``billing_grace_days``; every delivery is
verified, stored once in ``billing_events`` and applied once.

Configure in Paddle > Events > Notifications: URL
``https://app.caegis.club/api/billing/paddle/webhook``, the destination's secret key =
``PADDLE_WEBHOOK_SECRET``, events:

* ``subscription.created`` / ``subscription.activated`` / ``subscription.updated`` /
  ``subscription.resumed``: the subscription state. ``status == "active"`` with a billing period
  that ends in the future is "paid" (first payment, renewal, resume).
* ``subscription.past_due``: a renewal failed and Paddle is retrying. Access continues.
* ``subscription.canceled`` / ``subscription.paused``: no more renewals. Access continues to the
  end of the period already paid for.
* ``adjustment.created``: a refund or credit. The owner is told; access is not changed.
* ``transaction.completed``: grants the same entitlement if the transaction has a
  subscription and price we recognize (idempotent with the subscription events).

The payer's email comes from the Paddle customer (looked up with ``PADDLE_API_KEY``), never from
checkout ``custom_data`` alone: a visitor can set custom data from the browser, but the customer
email is the one Paddle collected and verified at checkout. ``custom_data.email`` is only a fallback
when no API key is configured.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.accounts import normalize_email, workspace_open
from app.billing.razorpay import PLAN_LABELS, _activate, _date
from app.config import Settings, get_settings
from app.models import BillingEvent, BillingSubscription, Workspace
from app.notify import Email, owner_emails
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session

log = logging.getLogger(__name__)

PAID_STATUSES = {"active"}
SUBSCRIPTION_EVENTS = {
    "subscription.created",
    "subscription.activated",
    "subscription.updated",
    "subscription.resumed",
    "subscription.past_due",
    "subscription.canceled",
    "subscription.paused",
    "subscription.trialing",
}
API_BASE = {"production": "https://api.paddle.com", "sandbox": "https://sandbox-api.paddle.com"}
ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "PYG", "UGX"}


# ------------------------------------------------------------------------------- signature


def parse_signature_header(header: str) -> tuple[int | None, list[str]]:
    """``ts=1671552777;h1=abc...`` -> (1671552777, ["abc..."]). Unknown parts are ignored."""
    ts: int | None = None
    hashes: list[str] = []
    for part in (header or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == "ts":
            try:
                ts = int(value)
            except ValueError:
                return None, []
        elif key == "h1" and value:
            hashes.append(value)
    return ts, hashes


def verify_signature(
    body: bytes,
    header: str,
    secret: str,
    *,
    tolerance_seconds: int = 300,
    now: float | None = None,
) -> bool:
    """Paddle-Signature: HMAC-SHA256 over ``"<ts>:<raw body>"`` with the destination's secret.

    Paddle's SDKs reject events older than 5 seconds by default; ``tolerance_seconds`` is wider
    because a retried delivery or a skewed clock would otherwise be refused, and replays are
    already ignored by event id. 0 turns the age check off.
    """
    if not header or not secret:
        return False
    ts, hashes = parse_signature_header(header)
    if ts is None or not hashes:
        return False
    if (
        tolerance_seconds
        and abs((now if now is not None else time.time()) - ts) > tolerance_seconds
    ):
        return False
    signed = f"{ts}:".encode() + body
    expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, h) for h in hashes)


# ------------------------------------------------------------------------------- helpers


def _dt(value: Any) -> datetime | None:
    """Paddle timestamps are RFC 3339 strings ("2024-05-12T10:37:59.556997Z")."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _money(amount: Any, currency: str) -> str:
    """ "6900" + USD -> "USD 69.00" (Paddle sends minor units as strings)."""
    try:
        minor = int(amount)
    except (TypeError, ValueError):
        return "—"
    if currency.upper() in ZERO_DECIMAL:
        return f"{currency.upper()} {minor:,}"
    return f"{currency.upper()} {minor / 100:,.2f}"


def _first_item(data: dict[str, Any]) -> dict[str, Any]:
    items = data.get("items")
    return items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}


def _price_of(data: dict[str, Any]) -> dict[str, Any]:
    item = _first_item(data)
    price = item.get("price")
    if isinstance(price, dict):
        if not price.get("id") and item.get("price_id"):
            return {**price, "id": item["price_id"]}
        return price
    if item.get("price_id"):
        return {"id": item["price_id"]}
    return {}


def _custom(data: dict[str, Any]) -> dict[str, Any]:
    value = data.get("custom_data")
    return value if isinstance(value, dict) else {}


def _plan_for(price_id: str, settings: Settings) -> dict[str, Any] | None:
    conf = settings.paddle_plans.get(price_id)
    return dict(conf) if conf else None


def _email_in(value: Any) -> str:
    return normalize_email(value if isinstance(value, str) else None)


def fetch_customer_email(customer_id: str, settings: Settings) -> str:
    """GET /customers/{id}. Raises on a network or API failure so Paddle retries the delivery."""
    if not customer_id or not settings.paddle_api_key:
        return ""
    base = API_BASE.get(settings.paddle_environment, API_BASE["production"])
    response = httpx.get(
        f"{base}/customers/{customer_id}",
        headers={"Authorization": f"Bearer {settings.paddle_api_key.get_secret_value()}"},
        timeout=10.0,
    )
    response.raise_for_status()
    email = (response.json().get("data") or {}).get("email")
    return _email_in(email)


def payer_email(data: dict[str, Any], settings: Settings) -> str:
    """Prefer an email already in the payload; otherwise GET /customers/{id}; custom_data last."""
    customer = data.get("customer") if isinstance(data.get("customer"), dict) else {}
    email = _email_in(customer.get("email"))
    if email:
        return email
    customer_id = str(data.get("customer_id") or customer.get("id") or "")
    if customer_id and settings.paddle_api_key:
        fetched = fetch_customer_email(customer_id, settings)
        if fetched:
            return fetched
    return _email_in(_custom(data).get("email"))


# ------------------------------------------------------------------------------- processing


def process_delivery(event_id: str, payload: dict[str, Any]) -> tuple[str, list[Email]]:
    """Store and process one verified delivery. Returns (outcome, emails to send after commit)."""
    settings = get_settings()
    event = str(payload.get("event_type") or "")[:64]
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    # Network call before the database transaction, so no row stays locked while we wait.
    email = ""
    if event in SUBSCRIPTION_EVENTS or event == "transaction.completed":
        email = payer_email(data, settings)
    with system_session() as db:
        inserted = db.execute(
            pg_insert(BillingEvent)
            .values(
                id=event_id[:80],
                received_at=datetime.now(UTC),
                event=event,
                entity_id=str(data.get("id") or "")[:64],
                payload=payload,
                outcome="",
            )
            .on_conflict_do_nothing(index_elements=["id"])
            .returning(BillingEvent.id)
        ).scalar()
        row = db.get(BillingEvent, event_id[:80], with_for_update=True)
        assert row is not None
        if inserted is None and row.processed_at is not None:
            db.commit()
            return "duplicate", []
        try:
            outcome, emails = handle_event(db, event, payload, payer_email=email)
        except Exception as exc:
            db.rollback()
            with system_session() as err_db:
                err_row = err_db.get(BillingEvent, event_id[:80])
                if err_row is not None:
                    err_row.outcome = f"error: {type(exc).__name__}: {exc}"[:2000]
                    err_db.commit()
            raise
        row = db.get(BillingEvent, event_id[:80])
        assert row is not None
        row.processed_at = datetime.now(UTC)
        row.outcome = outcome[:2000]
        db.commit()
        return outcome, emails


def handle_event(
    db: Session, event: str, payload: dict[str, Any], *, payer_email: str = ""
) -> tuple[str, list[Email]]:
    from app.partners import on_billing_event

    outcome, emails = _handle_event(db, event, payload, payer_email=payer_email)
    return outcome, emails + on_billing_event(db, "paddle", event, payload)


def _handle_event(
    db: Session, event: str, payload: dict[str, Any], *, payer_email: str = ""
) -> tuple[str, list[Email]]:
    settings = get_settings()
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    if event in SUBSCRIPTION_EVENTS:
        return _subscription_event(db, event, data, settings, payer_email)
    if event == "adjustment.created":
        currency = str(data.get("currency_code") or "")
        total = (
            (data.get("totals") or {}).get("total")
            if isinstance(data.get("totals"), dict)
            else None
        )
        text = (
            f"Paddle adjustment {data.get('id', '')} ({data.get('action', 'refund')}) of "
            f"{_money(total, currency)} on transaction {data.get('transaction_id', '')}"
            f" (subscription {data.get('subscription_id') or '—'}).\n"
            f"Reason: {data.get('reason') or '—'}\n"
            "Access was not changed. Suspend or shorten it from the admin page if needed."
        )
        return "adjustment noted", owner_emails("Paddle refund or credit", text, "owner_refund")
    if event == "transaction.completed":
        return _transaction_completed(db, data, settings, payer_email)
    return f"ignored {event}", []


def _transaction_completed(
    db: Session, data: dict[str, Any], settings: Settings, payer_email: str
) -> tuple[str, list[Email]]:
    """Grant on a completed subscription transaction (idempotent with subscription events)."""
    sub_id = str(data.get("subscription_id") or "")
    if not sub_id:
        return "recorded transaction.completed", []
    period = data.get("billing_period") or data.get("current_billing_period") or {}
    shaped = {
        "id": sub_id,
        "status": "active",
        "customer_id": data.get("customer_id"),
        "currency_code": data.get("currency_code"),
        "started_at": data.get("billed_at") or data.get("created_at"),
        "current_billing_period": period if isinstance(period, dict) else {},
        "items": data.get("items") or [],
        "custom_data": data.get("custom_data"),
    }
    return _subscription_event(db, "transaction.completed", shaped, settings, payer_email)


def _subscription_event(
    db: Session, event: str, data: dict[str, Any], settings: Settings, payer_email: str
) -> tuple[str, list[Email]]:
    sub_id = str(data.get("id") or "")
    if not sub_id:
        return "no subscription in payload", []
    status = str(data.get("status") or "")
    price = _price_of(data)
    unit = price.get("unit_price") if isinstance(price.get("unit_price"), dict) else {}
    currency = str(unit.get("currency_code") or data.get("currency_code") or "")
    period = data.get("current_billing_period")
    period = period if isinstance(period, dict) else {}
    period_start, period_end = _dt(period.get("starts_at")), _dt(period.get("ends_at"))

    rec = db.get(BillingSubscription, sub_id, with_for_update=True)
    if rec is None:
        rec = BillingSubscription(id=sub_id, kind="subscription")
        db.add(rec)
    rec.plan_id = str(price.get("id") or rec.plan_id or "")
    rec.status = status or rec.status
    rec.current_start = period_start or rec.current_start
    rec.current_end = period_end or rec.current_end
    rec.email = payer_email or normalize_email(str(_custom(data).get("email") or "")) or rec.email
    # amount_paise stays 0 for Paddle (it would print as rupees); the label goes in the emails.
    amount_text = _money(unit.get("amount"), currency) if unit.get("amount") else "—"
    conf = _plan_for(rec.plan_id, settings)
    if conf:
        rec.plan = str(conf["plan"])
    db.flush()

    if event in {"subscription.past_due"} or (
        event == "subscription.updated" and status == "past_due"
    ):
        return _past_due(db, rec, settings)
    if status == "canceled" or event == "subscription.canceled":
        return _ended(db, rec, "canceled", settings)
    if status == "paused" or event == "subscription.paused":
        return _ended(db, rec, "paused", settings)

    if status in PAID_STATUSES:
        if conf is None:
            return f"unknown price {rec.plan_id}", owner_emails(
                "Payment for an unknown Paddle price",
                f"Subscription {sub_id} ({rec.email or 'no email'}) is on price {rec.plan_id}, "
                "which is not in PADDLE_PLANS, so no account was activated.",
                "owner_unknown_plan",
            )
        if not rec.email:
            return "no payer email (set PADDLE_API_KEY)", owner_emails(
                "Paddle payment without a payer email",
                f"Subscription {sub_id} is active but its customer email could not be read, so "
                "no account was activated. Check PADDLE_API_KEY, or create the account from the "
                "admin page.",
                "owner_payment_no_email",
            )
        anchor = _dt(data.get("started_at")) or period_start or datetime.now(UTC)
        until = (period_end or datetime.now(UTC) + timedelta(days=31)) + timedelta(
            days=settings.billing_grace_days
        )
        # Apply each billing period once: created/activated/updated all arrive for a payment.
        key = f"period:{period_end.isoformat() if period_end else 'none'}"
        previous_key = rec.last_payment_id
        rec.last_payment_id = key[:64]
        known = db.get(Workspace, rec.workspace_id) if rec.workspace_id else None
        if known is not None and key == previous_key and workspace_open(known):
            known.paid_until = max(until, known.paid_until) if known.paid_until else until
            known.status = "active"
            return f"period updated: {rec.email} until {known.paid_until.isoformat()}", []
        return _activate(db, rec, conf, anchor, until, event, settings, amount_text=amount_text)

    return f"recorded {event} ({status or 'no status'})", []


def _ws(db: Session, rec: BillingSubscription) -> Workspace | None:
    return db.get(Workspace, rec.workspace_id) if rec.workspace_id else None


def _past_due(db: Session, rec: BillingSubscription, settings: Settings) -> tuple[str, list[Email]]:
    ws = _ws(db, rec)
    if ws is not None and ws.id != DEFAULT_WORKSPACE_ID:
        ws.status = "past_due"
    who = rec.email or rec.id
    emails = owner_emails(
        f"Renewal payment failed: {who}",
        f"Paddle could not charge {who} for {PLAN_LABELS.get(rec.plan, rec.plan)} and will retry. "
        f"Access continues until {_date(ws.paid_until if ws else None)}.",
        "owner_payment_failed",
    )
    if rec.email:
        emails.append(
            Email(
                to=rec.email,
                subject="Your Caegis payment didn't go through",
                text=(
                    "We couldn't take this period's payment for your Caegis plan. Paddle will "
                    "try again automatically; you can update your payment method from the link "
                    "in Paddle's email.\n\nYour account keeps working in the meantime."
                ),
                kind="payment_failed",
            )
        )
    return "marked past due", emails


def _ended(
    db: Session, rec: BillingSubscription, state: str, settings: Settings
) -> tuple[str, list[Email]]:
    ws = _ws(db, rec)
    if ws is not None and ws.id != DEFAULT_WORKSPACE_ID:
        ws.status = "halted" if state == "paused" else "cancelled"
    who = rec.email or rec.id
    until_text = _date(ws.paid_until if ws else None)
    emails = owner_emails(
        f"Subscription {state}: {who}",
        f"{who}'s subscription {rec.id} is {state}. Access continues until {until_text}, then new "
        "reviews pause.",
        f"owner_subscription_{state}",
    )
    if rec.email:
        emails.append(
            Email(
                to=rec.email,
                subject="Your Caegis subscription has ended",
                text=(
                    f"Your Caegis subscription was {state}. You can keep using Caegis until "
                    f"{until_text}; after that new reviews pause and your existing reviews stay "
                    "available until they expire.\n\nTo continue, subscribe again on our pricing "
                    "page."
                ),
                kind=f"subscription_{state}",
                action_url=settings.pricing_url_paddle,
                action_label="See plans",
            )
        )
    return f"subscription {state}", emails


def subscriptions_for(db: Session, workspace_id: Any) -> list[BillingSubscription]:
    return list(
        db.scalars(
            select(BillingSubscription)
            .where(BillingSubscription.workspace_id == workspace_id)
            .order_by(BillingSubscription.updated_at.desc())
        ).all()
    )
