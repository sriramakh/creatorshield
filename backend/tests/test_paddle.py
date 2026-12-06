"""Paddle webhook (US/UK payments): signature, event handling and plan activation.

Self-contained: the handler tests run against an in-memory SQLite database holding only the
tables the billing flow touches, so they do not need Postgres or Redis. The row-level-security
behaviour of the real database is covered by test_accounts.py (same ``_activate`` code path).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

os.environ.setdefault("APP_ENV", "test")
os.environ.setdefault("DATABASE_URL", "sqlite://")

from sqlalchemy import create_engine, event, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.billing import paddle  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Base  # noqa: E402
from app.models import BillingSubscription, User, Workspace  # noqa: E402
from app.tenancy import DEFAULT_WORKSPACE_ID  # noqa: E402

SECRET = "pdl_ntfset_test"
PRICE_US = "pri_us_creator"
PRICE_UK = "pri_uk_creator"


# ------------------------------------------------------------------------------- signature


def _header(body: bytes, ts: int, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), f"{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return f"ts={ts};h1={digest}"


def test_signature_accepts_the_real_scheme_and_rejects_everything_else() -> None:
    body = b'{"event_id":"evt_1"}'
    now = 1_800_000_000
    good = _header(body, now)
    assert paddle.verify_signature(body, good, SECRET, now=now + 2)
    # tampered body, wrong secret, missing parts, garbage
    assert not paddle.verify_signature(body + b" ", good, SECRET, now=now)
    assert not paddle.verify_signature(body, good, "other", now=now)
    assert not paddle.verify_signature(body, "", SECRET, now=now)
    assert not paddle.verify_signature(body, f"ts={now}", SECRET, now=now)
    assert not paddle.verify_signature(body, "h1=abc", SECRET, now=now)
    assert not paddle.verify_signature(body, "ts=notanumber;h1=abc", SECRET, now=now)
    assert not paddle.verify_signature(body, good, "", now=now)


def test_signature_age_check_and_key_rotation() -> None:
    body = b"{}"
    now = 1_800_000_000
    old = _header(body, now - 1000)
    assert not paddle.verify_signature(body, old, SECRET, tolerance_seconds=300, now=now)
    assert paddle.verify_signature(body, old, SECRET, tolerance_seconds=0, now=now)
    # During secret rotation Paddle may send several h1 values: any one may match.
    rotated = f"ts={now};h1={'0' * 64};" + _header(body, now).split(";", 1)[1]
    assert paddle.verify_signature(body, rotated, SECRET, now=now)


def test_money_and_timestamps() -> None:
    assert paddle._money("6900", "USD") == "USD 69.00"
    assert paddle._money("5500", "gbp") == "GBP 55.00"
    assert paddle._money(None, "USD") == "—"
    assert paddle._dt("2026-12-05T10:00:00.5Z") == datetime(
        2026, 12, 5, 10, 0, 0, 500000, tzinfo=UTC
    )
    assert paddle._dt("nonsense") is None


# ------------------------------------------------------------------------------- handlers


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setenv("PADDLE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv(
        "PADDLE_PLANS",
        json.dumps(
            {
                PRICE_US: {"plan": "creator_monthly", "review_limit": 100},
                PRICE_UK: {"plan": "creator_monthly", "review_limit": 100},
            }
        ),
    )
    monkeypatch.setenv("OWNER_NOTIFY_EMAILS", '["owner@caegis.club"]')
    monkeypatch.setenv("EMAIL_PROVIDER", "none")
    get_settings.cache_clear()
    engine = create_engine("sqlite://")
    for table in Base.metadata.sorted_tables:
        with contextlib.suppress(Exception):  # tenant tables use Postgres-only defaults
            table.create(engine)
    with Session(engine) as session:
        # SQLite drops time zones; Postgres (production) keeps them. Put UTC back on load/refresh.
        def _utc(target: Any, *_args: Any) -> None:
            for key, value in list(vars(target).items()):
                if isinstance(value, datetime) and value.tzinfo is None:
                    setattr(target, key, value.replace(tzinfo=UTC))

        event.listen(Workspace, "load", _utc)
        event.listen(Workspace, "refresh", _utc)
        event.listen(BillingSubscription, "load", _utc)
        event.listen(BillingSubscription, "refresh", _utc)
        yield session
        for model in (Workspace, BillingSubscription):
            event.remove(model, "load", _utc)
            event.remove(model, "refresh", _utc)
    get_settings.cache_clear()


def sub_payload(
    event: str,
    *,
    status: str = "active",
    sub_id: str = "sub_01A",
    price: str = PRICE_US,
    currency: str = "USD",
    amount: str = "6900",
    end: datetime | None = None,
    custom_email: str | None = None,
) -> dict[str, Any]:
    end = end or datetime.now(UTC) + timedelta(days=30)
    return {
        "event_id": f"evt_{event}_{sub_id}_{end.timestamp():.0f}",
        "event_type": event,
        "occurred_at": datetime.now(UTC).isoformat(),
        "data": {
            "id": sub_id,
            "status": status,
            "customer_id": "ctm_01",
            "currency_code": currency,
            "started_at": (end - timedelta(days=30)).isoformat(),
            "current_billing_period": {
                "starts_at": (end - timedelta(days=30)).isoformat(),
                "ends_at": end.isoformat(),
            },
            "custom_data": {"email": custom_email} if custom_email else None,
            "items": [
                {
                    "price_id": price,
                    "quantity": 1,
                    "price": {
                        "id": price,
                        "unit_price": {"amount": amount, "currency_code": currency},
                    },
                }
            ],
        },
    }


def handle(db: Session, payload: dict[str, Any], email: str = "maya@example.com"):
    outcome, emails = paddle.handle_event(db, payload["event_type"], payload, payer_email=email)
    db.commit()
    return outcome, emails


def aware(moment: datetime | None) -> datetime:
    """SQLite stores naive datetimes; Postgres (production) keeps the zone."""
    assert moment is not None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def workspace_of(db: Session, email: str) -> Workspace:
    user = db.scalar(select(User).where(User.email == email))
    assert user is not None
    ws = db.get(Workspace, user.workspace_id)
    assert ws is not None
    return ws


def test_first_payment_creates_the_account_once(db: Session) -> None:
    end = datetime.now(UTC) + timedelta(days=30)
    outcome, emails = handle(db, sub_payload("subscription.created", end=end))
    assert outcome.startswith("account created")
    assert sorted(m.kind for m in emails) == ["owner_new_subscriber", "welcome"]
    ws = workspace_of(db, "maya@example.com")
    assert ws.plan == "creator_monthly" and ws.review_limit == 100 and ws.status == "active"
    assert abs((aware(ws.paid_until) - (end + timedelta(days=3))).total_seconds()) < 5
    owner = next(m for m in emails if m.kind == "owner_new_subscriber")
    assert "USD 69.00" in owner.text and "₹" not in owner.text
    # activated + updated for the same payment: applied once, no second account, no emails
    for name in ("subscription.activated", "subscription.updated"):
        outcome, emails = handle(db, sub_payload(name, end=end))
        assert outcome.startswith("period updated") and emails == []
    assert len(db.scalars(select(Workspace)).all()) == 1
    rec = db.get(BillingSubscription, "sub_01A")
    assert rec is not None and rec.amount_paise == 0 and rec.email == "maya@example.com"


def test_uk_price_is_priced_in_pounds(db: Session) -> None:
    _, emails = handle(
        db, sub_payload("subscription.activated", price=PRICE_UK, currency="GBP", amount="5500")
    )
    assert any("GBP 55.00" in m.text for m in emails if m.kind == "owner_new_subscriber")


def test_renewal_extends_access_and_tells_the_owner(db: Session) -> None:
    first_end = datetime.now(UTC) + timedelta(days=30)
    handle(db, sub_payload("subscription.created", end=first_end))
    outcome, emails = handle(
        db, sub_payload("subscription.updated", end=first_end + timedelta(days=30))
    )
    assert outcome.startswith("renewed")
    assert [m.kind for m in emails] == ["owner_payment"]
    ws = workspace_of(db, "maya@example.com")
    assert aware(ws.paid_until) > datetime.now(UTC) + timedelta(days=60)


def test_a_paying_trial_user_is_upgraded_in_place(db: Session) -> None:
    from app.accounts import create_trial

    user = create_trial(db, "maya@example.com")
    db.commit()
    trial_ws = user.workspace_id
    outcome, emails = handle(db, sub_payload("subscription.created"))
    assert outcome.startswith("upgraded from trial")
    ws = workspace_of(db, "maya@example.com")
    assert ws.id == trial_ws and ws.plan == "creator_monthly"
    assert "owner_new_subscriber" in {m.kind for m in emails}


def test_past_due_then_canceled_keep_access_to_the_end_of_the_period(db: Session) -> None:
    handle(db, sub_payload("subscription.created"))
    outcome, emails = handle(db, sub_payload("subscription.past_due", status="past_due"))
    assert outcome == "marked past due"
    assert sorted(m.kind for m in emails) == ["owner_payment_failed", "payment_failed"]
    assert workspace_of(db, "maya@example.com").status == "past_due"

    outcome, emails = handle(db, sub_payload("subscription.canceled", status="canceled"))
    assert outcome == "subscription canceled"
    assert sorted(m.kind for m in emails) == [
        "owner_subscription_canceled",
        "subscription_canceled",
    ]
    ws = workspace_of(db, "maya@example.com")
    assert ws.status == "cancelled"
    assert aware(ws.paid_until) > datetime.now(UTC)  # still usable


def test_unknown_price_and_missing_email_do_not_activate_anything(db: Session) -> None:
    outcome, emails = handle(db, sub_payload("subscription.created", price="pri_other"))
    assert outcome.startswith("unknown price")
    assert [m.kind for m in emails] == ["owner_unknown_plan"]
    outcome, emails = handle(db, sub_payload("subscription.created", sub_id="sub_02"), email="")
    assert outcome.startswith("no payer email")
    assert [m.kind for m in emails] == ["owner_payment_no_email"]
    assert db.scalars(select(User)).all() == []


def test_custom_data_email_is_only_a_fallback(db: Session) -> None:
    _, _ = handle(
        db,
        sub_payload("subscription.created", custom_email="Fallback@Example.com"),
        email="",
    )
    assert workspace_of(db, "fallback@example.com").plan == "creator_monthly"


def test_a_payment_never_changes_the_pilot_workspace(db: Session) -> None:
    db.add(Workspace(id=DEFAULT_WORKSPACE_ID, name="pilot", plan="pilot", status="active"))
    db.flush()
    db.add(User(email="owner@caegis.club", workspace_id=DEFAULT_WORKSPACE_ID, role="owner"))
    db.commit()
    outcome, emails = handle(db, sub_payload("subscription.created"), email="owner@caegis.club")
    assert outcome.startswith("payer belongs to the pilot workspace")
    assert [m.kind for m in emails] == ["owner_payment_pilot_email"]
    pilot = db.get(Workspace, DEFAULT_WORKSPACE_ID)
    assert pilot is not None and pilot.plan == "pilot"



def test_transaction_completed_grants_access(db: Session) -> None:
    end = datetime.now(UTC) + timedelta(days=30)
    payload = {
        "event_id": "evt_txn_1",
        "event_type": "transaction.completed",
        "data": {
            "id": "txn_01",
            "subscription_id": "sub_txn",
            "customer_id": "ctm_01",
            "currency_code": "USD",
            "billing_period": {
                "starts_at": (end - timedelta(days=30)).isoformat(),
                "ends_at": end.isoformat(),
            },
            "items": [
                {
                    "price_id": PRICE_US,
                    "price": {
                        "id": PRICE_US,
                        "unit_price": {"amount": "6900", "currency_code": "USD"},
                    },
                }
            ],
        },
    }
    outcome, emails = handle(db, payload, email="maya@example.com")
    assert outcome.startswith("account created")
    assert workspace_of(db, "maya@example.com").plan == "creator_monthly"
    # Same period again is idempotent.
    outcome, emails = handle(db, payload, email="maya@example.com")
    assert outcome.startswith("period updated") and emails == []


def test_refund_adjustment_only_notifies_the_owner(db: Session) -> None:
    payload = {
        "event_id": "evt_adj",
        "event_type": "adjustment.created",
        "data": {
            "id": "adj_1",
            "action": "refund",
            "transaction_id": "txn_1",
            "subscription_id": "sub_01A",
            "currency_code": "USD",
            "reason": "customer request",
            "totals": {"total": "6900"},
        },
    }
    outcome, emails = handle(db, payload)
    assert outcome == "adjustment noted"
    assert [m.kind for m in emails] == ["owner_refund"] and "USD 69.00" in emails[0].text


def test_unrelated_events_are_ignored(db: Session) -> None:
    outcome, emails = handle(db, {"event_id": "e", "event_type": "customer.created", "data": {}})
    assert outcome == "ignored customer.created" and emails == []


# ------------------------------------------------------------------------------- route


def _client(monkeypatch: pytest.MonkeyPatch, secret: str | None):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import billing

    if secret:
        monkeypatch.setenv("PADDLE_WEBHOOK_SECRET", secret)
    else:
        monkeypatch.delenv("PADDLE_WEBHOOK_SECRET", raising=False)
    get_settings.cache_clear()
    app = FastAPI()
    app.include_router(billing.router)
    return TestClient(app)


def test_route_refuses_unsigned_and_unconfigured_deliveries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b'{"event_id":"evt_1","event_type":"subscription.created","data":{}}'
    client = _client(monkeypatch, None)
    assert client.post("/api/billing/paddle/webhook", content=body).status_code == 503
    client = _client(monkeypatch, SECRET)
    assert client.post("/api/billing/paddle/webhook", content=body).status_code == 400
    bad = {"Paddle-Signature": _header(body, int(time.time()), "wrong-secret")}
    assert client.post("/api/billing/paddle/webhook", content=body, headers=bad).status_code == 400
    get_settings.cache_clear()


def test_route_passes_a_signed_delivery_to_the_handler(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    def fake(event_id: str, payload: dict[str, Any]):
        seen.append((event_id, payload))
        return "ok", []

    monkeypatch.setattr(paddle, "process_delivery", fake)
    client = _client(monkeypatch, SECRET)
    body = b'{"event_id":"evt_7","event_type":"subscription.created","data":{"id":"sub_1"}}'
    ok = {"Paddle-Signature": _header(body, int(time.time()))}
    assert client.post("/api/billing/paddle/webhook", content=body, headers=ok).status_code == 200
    assert seen and seen[0][0] == "evt_7" and seen[0][1]["data"]["id"] == "sub_1"
    get_settings.cache_clear()
