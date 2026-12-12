"""Razorpay webhooks: a payment creates or reactivates the payer's workspace automatically.

Events handled (configure these in Razorpay Dashboard > Settings > Webhooks):

* ``subscription.activated`` / ``subscription.charged`` / ``subscription.resumed``: the
  subscription is
  paid. The payer's email (from the payment) finds or creates their account; access runs to the end
  of
  the paid period plus ``billing_grace_days``.
* ``subscription.pending``: a renewal failed and Razorpay is retrying. Access continues; both sides
  are told.
* ``subscription.halted`` / ``subscription.cancelled`` / ``subscription.completed``: no more
  renewals.
  Access continues to the end of the period already paid for.
* ``payment.captured`` without an invoice: a one-time payment (Payment Page), matched by amount to
  ``razorpay_one_time``.
* ``refund.processed``: the owner is told (access is not changed automatically).

Every delivery is verified with the webhook secret (HMAC-SHA256 of the raw body) before anything is
read, stored in ``billing_events``, and processed once even if Razorpay sends it again.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.accounts import (
    create_customer,
    find_user,
    issue_login_token,
    login_link,
    normalize_email,
    workspace_open,
)
from app.config import Settings, get_settings
from app.models import BillingEvent, BillingSubscription, User, Workspace
from app.notify import Email, owner_emails
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session

log = logging.getLogger(__name__)

PAID_EVENTS = {"subscription.activated", "subscription.charged", "subscription.resumed"}
ENDED_EVENTS = {"subscription.halted", "subscription.cancelled", "subscription.completed"}
PLAN_LABELS = {
    "pilot": "Pilot",
    "manual": "Custom plan",
    "trial": "Free trial",
    "creator_monthly": "Individual Creator (monthly)",
    "creator_yearly": "Individual Creator (yearly)",
    "creator_month_pass": "Individual Creator (one month)",
}


def verify_signature(body: bytes, signature: str, secret: str) -> bool:
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def _ts(value: Any) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(value), UTC) if value else None
    except (TypeError, ValueError, OverflowError):
        return None


def _rupees(paise: int) -> str:
    return f"₹{paise / 100:,.2f}".replace(".00", "")


def _date(moment: datetime | None) -> str:
    return f"{moment.day} {moment:%B %Y}" if moment else "—"


def _entity(payload: dict[str, Any], name: str) -> dict[str, Any]:
    value = (payload.get("payload") or {}).get(name) or {}
    entity = value.get("entity") if isinstance(value, dict) else None
    return entity if isinstance(entity, dict) else {}


def _email_from(*entities: dict[str, Any]) -> str:
    for entity in entities:
        for candidate in (
            entity.get("email"),
            (entity.get("notes") or {}).get("email")
            if isinstance(entity.get("notes"), dict)
            else None,
        ):
            email = normalize_email(candidate if isinstance(candidate, str) else None)
            if email:
                return email
    return ""


# ------------------------------------------------------------------------------- processing


def process_delivery(event_id: str, payload: dict[str, Any]) -> tuple[str, list[Email]]:
    """Store and process one verified delivery. Returns (outcome, emails to send after commit)."""
    event = str(payload.get("event") or "")[:64]
    with system_session() as db:
        inserted = db.execute(
            pg_insert(BillingEvent)
            .values(
                id=event_id[:80],
                received_at=datetime.now(UTC),
                event=event,
                entity_id="",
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
            outcome, emails = handle_event(db, event, payload)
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
        sub = _entity(payload, "subscription")
        pay = _entity(payload, "payment")
        row.entity_id = str(sub.get("id") or pay.get("id") or "")[:64]
        db.commit()
        return outcome, emails


def handle_event(db: Session, event: str, payload: dict[str, Any]) -> tuple[str, list[Email]]:
    from app.partners import on_billing_event

    outcome, emails = _handle_event(db, event, payload)
    return outcome, emails + on_billing_event(db, "razorpay", event, payload)


def _handle_event(db: Session, event: str, payload: dict[str, Any]) -> tuple[str, list[Email]]:
    settings = get_settings()
    if event.startswith("subscription."):
        return _subscription_event(db, event, payload, settings)
    if event == "payment.captured":
        return _one_time_payment(db, payload, settings)
    if event in {"refund.processed", "refund.created"}:
        refund = _entity(payload, "refund")
        pay = _entity(payload, "payment")
        text = (
            f"Refund {refund.get('id', '')} of {_rupees(int(refund.get('amount') or 0))} "
            "for payment "
            f"{refund.get('payment_id') or pay.get('id', '')} ({_email_from(pay) or 'no email'}).\n"
            "Access was not changed. Suspend or shorten it from the admin page if needed."
        )
        return "refund noted", owner_emails("Refund issued", text, "owner_refund")
    return f"ignored {event}", []


def _plan_for(plan_id: str, settings: Settings) -> dict[str, Any] | None:
    conf = settings.razorpay_plans.get(plan_id)
    return dict(conf) if conf else None


def _subscription_event(
    db: Session, event: str, payload: dict[str, Any], settings: Settings
) -> tuple[str, list[Email]]:
    sub = _entity(payload, "subscription")
    pay = _entity(payload, "payment")
    sub_id = str(sub.get("id") or "")
    if not sub_id:
        return "no subscription in payload", []
    rec = db.get(BillingSubscription, sub_id, with_for_update=True)
    if rec is None:
        rec = BillingSubscription(id=sub_id, kind="subscription")
        db.add(rec)
    rec.plan_id = str(sub.get("plan_id") or rec.plan_id or "")
    rec.status = str(sub.get("status") or rec.status)
    rec.current_start = _ts(sub.get("current_start")) or rec.current_start
    rec.current_end = _ts(sub.get("current_end")) or rec.current_end
    rec.email = _email_from(pay, sub) or rec.email
    rec.contact = str(pay.get("contact") or rec.contact or "")[:32]
    previous_payment = rec.last_payment_id
    if pay.get("id"):
        rec.last_payment_id = str(pay["id"])[:64]
        rec.amount_paise = int(pay.get("amount") or rec.amount_paise or 0)
    conf = _plan_for(rec.plan_id, settings)
    if conf:
        rec.plan = str(conf["plan"])
    db.flush()

    if event in PAID_EVENTS:
        if conf is None:
            return f"unknown plan {rec.plan_id}", owner_emails(
                "Payment for an unknown plan",
                f"Subscription {sub_id} ({rec.email or 'no email'}) is on plan {rec.plan_id}, "
                "which is "
                "not in RAZORPAY_PLANS, so no account was activated.",
                "owner_unknown_plan",
            )
        if not rec.email:
            return "waiting for the payer's email", []  # the next charged event carries it
        anchor = _ts(sub.get("start_at")) or rec.current_start or datetime.now(UTC)
        until = (rec.current_end or datetime.now(UTC) + timedelta(days=31)) + timedelta(
            days=settings.billing_grace_days
        )
        # activated and charged both arrive for the first payment: apply a payment once.
        known = db.get(Workspace, rec.workspace_id) if rec.workspace_id else None
        same_payment = not pay.get("id") or str(pay.get("id")) == previous_payment
        if known is not None and same_payment and workspace_open(known):
            known.paid_until = max(until, known.paid_until) if known.paid_until else until
            known.status = "active"
            return f"period updated: {rec.email} until {known.paid_until.isoformat()}", []
        return _activate(db, rec, conf, anchor, until, event, settings)

    ws = db.get(Workspace, rec.workspace_id) if rec.workspace_id else None
    who = rec.email or sub_id
    if event == "subscription.pending":
        if ws is not None and ws.id != DEFAULT_WORKSPACE_ID:
            ws.status = "past_due"
        emails = owner_emails(
            f"Renewal payment failed: {who}",
            f"Razorpay could not charge {who} for {PLAN_LABELS.get(rec.plan, rec.plan)} "
            "and will retry. "
            f"Access continues until {_date(ws.paid_until if ws else None)}.",
            "owner_payment_failed",
        )
        if rec.email:
            emails.append(
                Email(
                    to=rec.email,
                    subject="Your Caegis payment didn't go through",
                    text=(
                        "We couldn't take this period's payment for your Caegis plan. Razorpay "
                        "will try again automatically; you can also update your payment method "
                        "from the link in "
                        "Razorpay's email.\n\nYour account keeps working in the meantime."
                    ),
                    kind="payment_failed",
                )
            )
        return "marked past due", emails
    if event in ENDED_EVENTS:
        if ws is not None and ws.id != DEFAULT_WORKSPACE_ID:
            ws.status = {"subscription.halted": "halted"}.get(event, "cancelled")
        state = event.split(".", 1)[1]
        until_text = _date(ws.paid_until if ws else None)
        emails = owner_emails(
            f"Subscription {state}: {who}",
            f"{who}'s subscription {sub_id} is {state}. Access continues until {until_text}, "
            "then new "
            "reviews pause.",
            f"owner_subscription_{state}",
        )
        if rec.email and event != "subscription.completed":
            reason = (
                "was paused after repeated failed payments"
                if event == "subscription.halted"
                else "has been cancelled"
            )
            emails.append(
                Email(
                    to=rec.email,
                    subject="Your Caegis subscription has ended",
                    text=(
                        f"Your Caegis subscription {reason}. You can keep using Caegis until "
                        f"{until_text}; after that new reviews pause and your existing reviews "
                        "stay "
                        "available until "
                        "they expire.\n\nTo continue, subscribe again on our pricing page."
                    ),
                    kind=f"subscription_{state}",
                    action_url=settings.pricing_url,
                    action_label="See plans",
                )
            )
        return f"subscription {state}", emails
    return f"recorded {event}", []


def _one_time_payment(
    db: Session, payload: dict[str, Any], settings: Settings
) -> tuple[str, list[Email]]:
    pay = _entity(payload, "payment")
    pay_id = str(pay.get("id") or "")
    if not pay_id:
        return "no payment in payload", []
    if pay.get("invoice_id") or pay.get("subscription_id"):
        return "subscription payment (handled by subscription events)", []
    amount = int(pay.get("amount") or 0)
    email = _email_from(pay)
    conf = settings.razorpay_one_time.get(str(amount)) if pay.get("currency") == "INR" else None
    if conf is None:
        return f"unmatched payment {amount}", owner_emails(
            "Payment that doesn't match a plan",
            f"Payment {pay_id} of {_rupees(amount)} {pay.get('currency', '')} from "
            f"{email or 'no email'} doesn't match a one-time plan, so no account was changed.",
            "owner_unmatched_payment",
        )
    rec = db.get(BillingSubscription, pay_id, with_for_update=True)
    if rec is None:
        rec = BillingSubscription(id=pay_id, kind="one_time")
        db.add(rec)
    rec.plan, rec.status, rec.email = str(conf["plan"]), "paid", email
    rec.contact = str(pay.get("contact") or "")[:32]
    rec.last_payment_id, rec.amount_paise = pay_id, amount
    if not email:
        return "one-time payment without an email", owner_emails(
            "Payment without an email",
            f"Payment {pay_id} of {_rupees(amount)} has no email, so no account was activated.",
            "owner_payment_no_email",
        )
    at = datetime.now(UTC)
    user = find_user(db, email)
    ws = db.get(Workspace, user.workspace_id) if user else None
    start = ws.paid_until if ws is not None and ws.paid_until and ws.paid_until > at else at
    until = start + timedelta(days=int(conf.get("days") or 30))
    rec.current_start, rec.current_end = start, until
    return _activate(db, rec, conf, at, until, "payment.captured", settings)


def _activate(
    db: Session,
    rec: BillingSubscription,
    conf: dict[str, Any],
    anchor: datetime,
    until: datetime,
    event: str,
    settings: Settings,
    amount_text: str | None = None,
) -> tuple[str, list[Email]]:
    """Create or extend the payer's workspace and queue the right emails.

    ``amount_text`` is for other billing providers (paddle.py): Razorpay leaves it unset and the
    amount is printed in rupees from ``rec.amount_paise``.
    """
    at = datetime.now(UTC)
    email = rec.email
    user = find_user(db, email)
    plan_label = PLAN_LABELS.get(str(conf["plan"]), str(conf["plan"]))
    amount = amount_text or (_rupees(rec.amount_paise) if rec.amount_paise else "—")
    if user is not None and user.workspace_id == DEFAULT_WORKSPACE_ID:
        return "payer belongs to the pilot workspace; not applied", owner_emails(
            f"Payment from a pilot-workspace email: {email}",
            f"{email} paid for {plan_label} ({rec.id}) but that email belongs to the pilot "
            "workspace, "
            "so no plan was changed. Create a separate account from the admin page if needed.",
            "owner_payment_pilot_email",
        )
    new_account = user is None
    if user is None:
        user = create_customer(db, email, workspace_name=email)
    ws = db.get(Workspace, user.workspace_id, with_for_update=True)
    assert ws is not None
    from_trial = not new_account and ws.plan == "trial"
    was_open = not new_account and workspace_open(ws, at) and ws.plan not in ("manual", "trial")
    ws.kind = "creator"
    ws.plan = str(conf["plan"])
    ws.review_limit = int(conf["review_limit"]) if conf.get("review_limit") is not None else None
    ws.status = "active"
    if not was_open or ws.cycle_anchor is None:
        ws.cycle_anchor = anchor
        ws.usage_alerts = []
    ws.paid_until = max(until, ws.paid_until) if ws.paid_until else until
    if not user.active:
        user.active = True
    rec.workspace_id = ws.id
    db.flush()

    emails: list[Email] = []
    if new_account or from_trial:
        token = issue_login_token(db, user, timedelta(days=settings.welcome_link_days))
        emails.append(
            Email(
                to=email,
                subject="Your Caegis account is ready"
                if new_account
                else "Your Caegis subscription is active",
                text=(
                    f"Thanks for subscribing to Caegis ({plan_label}). Your account is active "
                    f"and includes {ws.review_limit} video reviews a month.\n\n"
                    "Sign in with the button below (the link works once, for "
                    f'{settings.welcome_link_days} days), or choose "Continue with Google" on the '
                    f"sign-in page using {email}."
                ),
                kind="welcome",
                action_url=login_link(token, settings),
                action_label="Sign in to Caegis",
            )
        )
    elif not was_open:
        token = issue_login_token(db, user, timedelta(days=settings.welcome_link_days))
        emails.append(
            Email(
                to=email,
                subject="Your Caegis plan is active again",
                text=f"Your Caegis plan ({plan_label}) is active again until "
                f"{_date(ws.paid_until)}.",
                kind="reactivated",
                action_url=login_link(token, settings),
                action_label="Sign in to Caegis",
            )
        )
    if new_account or from_trial:
        title = "New subscriber" + (" (from free trial)" if from_trial else "")
    else:
        title = "Renewal" if was_open else "Reactivated"
    emails += owner_emails(
        f"{title}: {email} ({plan_label})",
        f"{title}: {email}\nPlan: {plan_label}\nAmount: {amount}\nReference: {rec.id} ({event})\n"
        f"Access until: {_date(ws.paid_until)}\nWorkspace: {ws.id}",
        "owner_new_subscriber" if new_account or from_trial else "owner_payment",
    )
    if new_account or from_trial:
        outcome = "account created" if new_account else "upgraded from trial"
    else:
        outcome = "renewed" if was_open else "reactivated"
    return f"{outcome}: {email} until {ws.paid_until.isoformat()}", emails


def subscriptions_for(db: Session, workspace_id: Any) -> list[BillingSubscription]:
    return list(
        db.scalars(
            select(BillingSubscription)
            .where(BillingSubscription.workspace_id == workspace_id)
            .order_by(BillingSubscription.updated_at.desc())
        ).all()
    )


def owners_of(db: Session, workspace_id: Any) -> list[User]:
    return list(db.scalars(select(User).where(User.workspace_id == workspace_id)).all())
