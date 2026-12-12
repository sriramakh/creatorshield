"""Caegis Club partner programme: partner accounts, referral credit, commission, statements and the
admin payout flow. No real email, Google, Razorpay or Paddle service is called."""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import partners
from app.billing import paddle
from app.models import (
    BillingSubscription,
    Partner,
    PartnerClick,
    PartnerCommission,
    PartnerStatement,
    Referral,
    User,
    Workspace,
)
from app.notify import Email
from app.partners import (
    account_month,
    close_months,
    create_partner,
    mask_email,
    net_of,
    paying_accounts,
    tier_for,
)
from app.tenancy import system_session
from tests.test_accounts import (  # noqa: F401  (fixtures)
    ORIGIN,
    app_client,
    customer,
    deliver,
    outbox,
    post,
    sign_in,
    sub_event,
    token_from,
)

PARTNER_COOKIE = "__Host-cs_partner"


@pytest.fixture(autouse=True)
def _owner(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    from app.config import get_settings

    monkeypatch.setenv("OWNER_NOTIFY_EMAILS", '["owner@caegis.club"]')
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture(autouse=True)
def _partner_mail(monkeypatch: pytest.MonkeyPatch, outbox: list[Email]) -> None:  # noqa: F811
    monkeypatch.setattr(
        "app.api.partner_routes.send_all", lambda messages, _s=outbox: _s.extend(messages)
    )
    monkeypatch.setattr("app.notify.send_all", lambda messages, _s=outbox: _s.extend(messages))


def make_partner(email: str = "pat@agency.example", code: str | None = None) -> Partner:
    with system_session() as db:
        partner, _ = create_partner(
            db, email, {"name": "Pat Lee", "company": "Lee Talent", "country": "IN"}
        )
        if code:
            partner.code = code
        db.commit()
        db.refresh(partner)
        db.expunge(partner)
        return partner


def partner_sign_in(client: TestClient, partner: Partner) -> None:
    with system_session() as db:
        p = db.get(Partner, partner.id)
        assert p is not None
        token = partners.create_partner_session(db, p)
        db.commit()
    client.cookies.set(PARTNER_COOKIE, token)


def credited(email: str) -> Referral | None:
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == email))
        assert user is not None
        ref = db.get(Referral, user.workspace_id)
        if ref is not None:
            db.expunge(ref)
        return ref


def commissions() -> list[PartnerCommission]:
    with system_session() as db:
        rows = list(db.scalars(select(PartnerCommission).order_by(PartnerCommission.paid_at)))
        for r in rows:
            db.expunge(r)
        return rows


# ------------------------------------------------------------------------------- pure rules


def test_rates_tiers_and_amounts() -> None:
    assert tier_for(0) == (-1, 0)
    assert tier_for(1) == (0, 2000)
    assert tier_for(99) == (0, 2000)
    assert tier_for(100) == (1, 2500)
    assert tier_for(500) == (2, 3000)
    first = datetime(2026, 1, 15, tzinfo=UTC)
    assert account_month(first, first) == 1
    assert account_month(first, datetime(2026, 2, 14, tzinfo=UTC)) == 2
    assert account_month(first, datetime(2026, 12, 15, tzinfo=UTC)) == 12
    assert account_month(first, datetime(2027, 1, 15, tzinfo=UTC)) == 13  # yearly renewal
    # ₹5,999 includes 18% GST (₹915.10) and a reported fee of ₹141.58.
    assert net_of(599900, "INR", 14158) == 599900 - 91510 - 14158
    assert net_of(6900, "USD", None, 0) == 6900 - 345  # estimated 5% fee
    assert mask_email("maya.rao@example.com") == "ma•••@example.com"


# ------------------------------------------------------------------------------- partner accounts


def test_partner_signs_up_with_an_emailed_link_and_sees_their_dashboard(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    body = {
        "email": "Pat@Agency.example",
        "name": "Pat Lee",
        "company": "Lee Talent",
        "country": "IN",
        "audience": "My roster of 40 creators",
        "terms": True,
    }
    assert (
        post(app_client, "/api/partners/signup", json={**body, "terms": False}).status_code == 422
    )
    assert post(app_client, "/api/partners/signup", json=body).json() == {"sent": True}
    link = outbox.pop()
    assert link.kind == "partner_signup_link" and "/partner/verify#token=pl." in (
        link.action_url or ""
    )
    with system_session() as db:
        assert db.scalar(select(Partner)) is None  # nothing exists until the email is confirmed

    assert (
        post(app_client, "/api/partners/verify", json={"token": token_from(link)}).status_code
        == 200
    )
    kinds = [m.kind for m in outbox]
    assert "partner_welcome" in kinds and "owner_new_partner" in kinds
    me = app_client.get("/api/partners/me").json()
    assert me["partner"]["email"] == "pat@agency.example"
    assert me["partner"]["code"].startswith("PATLEE")
    assert me["link"] == f"https://caegis.club/r/{me['partner']['code']}"
    assert me["tier"]["name"] == "Club Member" and me["tier"]["rate_bps"] == 2000
    assert me["tier"]["next"] == {
        "name": "Club Gold",
        "at": 100,
        "rate_bps": 2500,
        "remaining": 100,
    }
    # The link works once.
    assert (
        post(app_client, "/api/partners/verify", json={"token": token_from(link)}).status_code
        == 400
    )

    # Signing up again with the same address only sends a sign-in link.
    outbox.clear()
    post(app_client, "/api/partners/signup", json=body)
    assert [m.kind for m in outbox] == ["partner_login_link"]
    # A creator session is not a partner session, and vice versa.
    post(app_client, "/api/partners/logout")
    assert app_client.get("/api/partners/me").status_code == 401
    assert app_client.get("/api/auth/me").status_code == 401


def test_partner_login_answers_the_same_for_unknown_addresses(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    assert post(app_client, "/api/partners/login", json={"email": "nobody@x.example"}).json() == {
        "sent": True
    }
    assert [m.kind for m in outbox] == ["partner_no_account"]
    make_partner()
    outbox.clear()
    post(app_client, "/api/partners/login", json={"email": "pat@agency.example"})
    assert [m.kind for m in outbox] == ["partner_login_link"]


def test_payout_details_are_encrypted_and_the_code_can_change_until_first_referral(
    app_client: TestClient,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from cryptography.fernet import Fernet

    from app.config import get_settings

    monkeypatch.setenv("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    partner = make_partner()
    partner_sign_in(app_client, partner)
    details = {"name": "Pat Lee", "method": "upi", "details": "pat@okbank", "tax_id": "ABCDE1234F"}
    r = app_client.put("/api/partners/me/payout", json=details, headers={"Origin": ORIGIN})
    assert r.status_code == 200 and r.json()["details"] == "pat@okbank"
    with system_session() as db:
        stored = db.get(Partner, partner.id)
        assert stored is not None and "pat@okbank" not in stored.payout_details_enc
    assert app_client.get("/api/partners/me").json()["payout"]["complete"] is True

    put = lambda code: app_client.put(  # noqa: E731
        "/api/partners/me/code", json={"code": code}, headers={"Origin": ORIGIN}
    )
    assert put("no spaces!").status_code == 422
    assert put("patlee").json() == {"code": "PATLEE"}
    ws, _ = customer("maya@example.com", plan="trial")
    with system_session() as db:
        partners.attribute(db, ws, "PATLEE", "code")
        db.commit()
    assert put("PATNEW").status_code == 409


# ------------------------------------------------------------------------------- referral credit


def test_a_partner_link_counts_the_visit_and_credits_the_free_trial(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    partner = make_partner(code="PATLEE")
    r = app_client.get("/api/partners/r/patlee", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://caegis.club/?ref=PATLEE"
    cookie = r.headers["set-cookie"]
    assert "cg_ref=PATLEE" in cookie and "Max-Age=7776000" in cookie and "HttpOnly" not in cookie
    app_client.get("/api/partners/r/PATLEE", follow_redirects=False)  # same visitor, same day
    with system_session() as db:
        assert len(db.scalars(select(PartnerClick)).all()) == 1
    # Unknown codes just go to the site.
    r = app_client.get("/api/partners/r/NOPE99", follow_redirects=False)
    assert r.headers["location"] == "https://caegis.club/" and "set-cookie" not in r.headers

    app_client.cookies.set("cg_ref", "PATLEE")
    post(app_client, "/api/auth/email", json={"email": "maya@example.com"})
    signup = outbox.pop()
    app_client.cookies.delete("cg_ref")  # opened on another device: the code travels in the link
    assert (
        post(app_client, "/api/auth/email/verify", json={"token": token_from(signup)}).status_code
        == 200
    )
    ref = credited("maya@example.com")
    assert ref is not None and ref.partner_id == partner.id and ref.source == "link"
    note = next(m for m in outbox if m.kind == "partner_new_referral")
    assert note.to == "pat@agency.example" and "ma•••@example.com started a free trial" in note.text

    me_partner = TestClient(app_client.app, base_url=ORIGIN)
    partner_sign_in(me_partner, partner)
    dash = me_partner.get("/api/partners/me").json()
    assert dash["stats"]["clicks_total"] == 1 and dash["stats"]["signups"] == 1
    assert (
        dash["referrals"][0]["status"] == "trial"
        and dash["referrals"][0]["email"] == "ma•••@example.com"
    )
    assert dash["partner"]["code_editable"] is False


def test_a_typed_code_wins_over_the_cookie_and_partners_cannot_refer_themselves(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    make_partner(code="PATLEE")
    other = make_partner("sam@coach.example", code="SAMCOACH")
    app_client.cookies.set("cg_ref", "PATLEE")
    post(app_client, "/api/auth/email", json={"email": "maya@example.com", "ref": "samcoach"})
    post(app_client, "/api/auth/email/verify", json={"token": token_from(outbox.pop())})
    ref = credited("maya@example.com")
    assert ref is not None and ref.partner_id == other.id and ref.source == "code"

    app_client.cookies.clear()
    outbox.clear()
    post(app_client, "/api/auth/email", json={"email": "pat@agency.example", "ref": "PATLEE"})
    post(app_client, "/api/auth/email/verify", json={"token": token_from(outbox.pop())})
    assert credited("pat@agency.example") is None


def test_suspended_partners_codes_do_nothing(app_client: TestClient) -> None:  # noqa: F811
    partner = make_partner(code="PATLEE")
    with system_session() as db:
        p = db.get(Partner, partner.id)
        assert p is not None
        p.status = "suspended"
        db.commit()
    r = app_client.get("/api/partners/r/PATLEE", follow_redirects=False)
    assert r.headers["location"] == "https://caegis.club/"
    ws, _ = customer("maya@example.com", plan="trial")
    with system_session() as db:
        assert partners.attribute(db, ws, "PATLEE", "code") == []


# ------------------------------------------------------------------------------- payments


def charged(
    pay_id: str, amount: int = 599900, fee: int | None = 14158, **kw: Any
) -> dict[str, Any]:
    event = sub_event("subscription.charged", pay_id=pay_id, **kw)
    entity = event["payload"]["payment"]["entity"]
    entity["amount"] = amount
    entity["fee"] = fee
    entity["created_at"] = int(time.time())
    return event


def test_razorpay_payments_and_refunds_of_a_credited_trial_become_commission(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    make_partner(code="PATLEE")
    app_client.cookies.set("cg_ref", "PATLEE")
    post(app_client, "/api/auth/email", json={"email": "maya@example.com"})
    post(app_client, "/api/auth/email/verify", json={"token": token_from(outbox.pop())})
    outbox.clear()

    deliver(app_client, sub_event("subscription.activated", pay_id=None))
    deliver(app_client, charged("pay_1"))
    deliver(app_client, charged("pay_1"))  # the same payment twice counts once
    rows = commissions()
    assert len(rows) == 1
    row = rows[0]
    assert row.reference == "razorpay:pay_1" and row.currency == "INR" and row.account_month == 1
    assert row.net_minor == 599900 - 91510 - 14158 and row.rate_bps is None
    assert any(m.kind == "partner_first_payment" for m in outbox)

    refund = {
        "entity": "event",
        "event": "refund.processed",
        "payload": {
            "refund": {
                "entity": {
                    "id": "rfnd_1",
                    "amount": 599900,
                    "currency": "INR",
                    "payment_id": "pay_1",
                    "created_at": int(time.time()),
                }
            }
        },
    }
    deliver(app_client, refund)
    rows = commissions()
    assert [r.kind for r in rows] == ["payment", "refund"]
    assert rows[1].net_minor == -rows[0].net_minor and rows[1].original == "razorpay:pay_1"


def test_an_account_made_by_a_razorpay_payment_is_credited_at_its_first_sign_in(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    make_partner(code="PATLEE")
    deliver(app_client, charged("pay_9", sub_id="sub_direct"))
    assert commissions() == []  # not credited yet
    welcome = next(m for m in outbox if m.kind == "welcome")
    app_client.cookies.set("cg_ref", "PATLEE")
    assert (
        post(app_client, "/api/auth/email/verify", json={"token": token_from(welcome)}).status_code
        == 200
    )
    ref = credited("maya@example.com")
    assert ref is not None and ref.source == "signin"
    assert [r.reference for r in commissions()] == ["razorpay:pay_9"]  # earlier payment counted


def test_old_accounts_are_not_credited_by_a_late_cookie(app_client: TestClient) -> None:  # noqa: F811
    make_partner(code="PATLEE")
    ws, user = customer("maya@example.com", plan="creator_monthly")
    with system_session() as db:
        w = db.get(Workspace, ws)
        assert w is not None
        w.created_at = datetime.now(UTC) - timedelta(days=60)
        assert partners.attribute_late(db, ws, "PATLEE") == []
        db.commit()


def test_paddle_checkout_code_credits_the_account_and_counts_the_payment() -> None:
    make_partner(code="PATLEE")
    ws, _ = customer("joe@example.com", plan="creator_monthly")
    with system_session() as db:
        db.add(
            BillingSubscription(
                id="sub_pdl", kind="subscription", workspace_id=ws, email="joe@example.com"
            )
        )
        db.commit()
        data = {
            "id": "txn_1",
            "subscription_id": "sub_pdl",
            "custom_data": {"source": "caegis-site-pricing", "ref": "patlee"},
            "billed_at": datetime.now(UTC).isoformat(),
            "details": {
                "totals": {"total": "6900", "tax": "0", "fee": "395", "currency_code": "USD"}
            },
        }
        mail = partners.on_billing_event(db, "paddle", "transaction.completed", {"data": data})
        db.commit()
    assert {m.kind for m in mail} == {"partner_new_referral", "partner_first_payment"}
    (row,) = commissions()
    assert row.reference == "paddle:txn_1" and row.currency == "USD" and row.net_minor == 6505
    ref = credited("joe@example.com")
    assert ref is not None and ref.source == "checkout"

    adjustment = {
        "id": "adj_1",
        "action": "refund",
        "status": "approved",
        "transaction_id": "txn_1",
        "totals": {"total": "6900", "currency_code": "USD"},
    }
    with system_session() as db:
        partners.on_billing_event(db, "paddle", "adjustment.updated", {"data": adjustment})
        db.commit()
    assert [r.net_minor for r in commissions()] == [6505, -6505]


def test_paddle_handler_still_runs_partner_bookkeeping(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    monkeypatch.setattr(paddle, "_handle_event", lambda *a, **k: ("ok", []))
    monkeypatch.setattr(
        "app.partners.on_billing_event",
        lambda db, provider, event, payload: seen.append(event) or [],
    )
    with system_session() as db:
        assert paddle.handle_event(db, "transaction.completed", {"data": {}}) == ("ok", [])
    assert seen == ["transaction.completed"]


# ------------------------------------------------------------------------------- statements


def _credited_account(email: str, partner: Partner, *, agency: bool = False) -> uuid.UUID:
    ws, _ = customer(
        email,
        plan="manual" if agency else "creator_monthly",
        kind="agency" if agency else "creator",
    )
    with system_session() as db:
        db.add(Referral(workspace_id=ws, partner_id=partner.id, source="code"))
        db.commit()
    return ws


def _pay(ws: uuid.UUID, ref: str, net: int, at: datetime, currency: str = "INR") -> None:
    with system_session() as db:
        partners.record_payment(
            db,
            workspace_id=ws,
            reference=ref,
            kind="payment",
            paid_at=at,
            currency=currency,
            gross=net,
            net=net,
        )
        db.commit()


def test_month_close_sets_rates_carries_small_balances_and_schedules_payouts() -> None:
    partner = make_partner(code="PATLEE")
    nov = datetime(2026, 11, 10, tzinfo=UTC)
    a = _credited_account("a@example.com", partner)
    b = _credited_account("b@example.com", partner)
    _pay(a, "t:a1", 500000, nov)
    _pay(b, "t:b1", 500000, nov)
    with system_session() as db:
        assert paying_accounts(db, partner.id, date(2026, 11, 1)) == 2
        mail = close_months(db, datetime(2026, 12, 2, tzinfo=UTC))
        db.commit()
        (st,) = db.scalars(select(PartnerStatement)).all()
        assert st.tier_bps == 2000 and st.earned_minor == 200000 and st.status == "due"
        assert st.due_on == date(2027, 1, 14)  # 45 days after the month ends
    assert {m.kind for m in mail} == {"partner_statement", "owner_partner_statements"}
    # Closing again changes nothing.
    with system_session() as db:
        assert close_months(db, datetime(2026, 12, 3, tzinfo=UTC)) == []

    # A small December balance carries into January.
    _pay(a, "t:a2", 50000, datetime(2026, 12, 10, tzinfo=UTC))  # 20% = ₹100, under ₹2,000
    _pay(a, "t:a3", 1000000, datetime(2027, 1, 10, tzinfo=UTC))
    with system_session() as db:
        close_months(db, datetime(2027, 2, 1, tzinfo=UTC))
        db.commit()
        rows = {s.month: s for s in db.scalars(select(PartnerStatement))}
        assert rows[date(2026, 12, 1)].status == "rolled"
        jan = rows[date(2027, 1, 1)]
        assert jan.carried_in_minor == 10000 and jan.total_minor == 210000 and jan.status == "due"


def test_after_twelve_months_the_tail_rate_applies_and_agencies_earn_their_own_rate() -> None:
    partner = make_partner(code="PATLEE")
    old = _credited_account("old@example.com", partner)
    agency = _credited_account("agency@example.com", partner, agency=True)
    _pay(old, "t:o1", 100000, datetime(2025, 10, 5, tzinfo=UTC))
    with system_session() as db:
        close_months(db, datetime(2025, 11, 2, tzinfo=UTC))
        db.commit()
    _pay(old, "t:o2", 100000, datetime(2026, 11, 5, tzinfo=UTC))  # month 14
    _pay(agency, "t:g1", 1800000, datetime(2026, 11, 6, tzinfo=UTC))  # 3 creator plans' worth
    with system_session() as db:
        assert paying_accounts(db, partner.id, date(2026, 11, 1)) == 1 + 3
        close_months(db, datetime(2026, 12, 1, tzinfo=UTC))
        db.commit()
        rates = {c.reference: c.rate_bps for c in db.scalars(select(PartnerCommission))}
    assert rates == {"t:o1": 2000, "t:o2": 1000, "t:g1": 1500}


def test_admin_sees_partners_marks_payouts_paid_and_credits_accounts(
    app_client: TestClient,  # noqa: F811
    outbox: list[Email],  # noqa: F811
) -> None:
    partner = make_partner(code="PATLEE")
    ws = _credited_account("a@example.com", partner)
    _pay(ws, "t:a1", 1500000, datetime(2026, 10, 10, tzinfo=UTC))
    with system_session() as db:
        close_months(db, datetime(2026, 11, 2, tzinfo=UTC))
        db.commit()

    maya_ws, maya = customer("maya@example.com")
    sign_in(app_client, maya_ws, maya)
    assert app_client.get("/api/admin/partners").status_code == 403

    owner_ws, owner = customer("owner@caegis.club")
    sign_in(app_client, owner_ws, owner)
    data = app_client.get("/api/admin/partners").json()
    assert data["partners"][0]["code"] == "PATLEE" and data["partners"][0]["signups"] == 1
    (st,) = data["statements"]
    assert st["status"] == "due" and st["total_minor"] == 300000

    r = post(
        app_client, f"/api/admin/partner-statements/{st['id']}/paid", json={"reference": "UTR123"}
    )
    assert r.status_code == 200 and r.json()["status"] == "paid"
    paid = next(m for m in outbox if m.kind == "partner_paid")
    assert "₹3,000.00" in paid.text and "UTR123" in paid.text
    assert (
        post(app_client, f"/api/admin/partner-statements/{st['id']}/paid", json={}).status_code
        == 409
    )

    # Credit an agency by hand, then record its invoice.
    customer("bigagency@example.com", kind="agency")
    r = post(
        app_client,
        "/api/admin/partners/credit",
        json={"account_email": "bigagency@example.com", "code": "patlee"},
    )
    assert r.status_code == 200
    r = post(
        app_client,
        "/api/admin/partners/manual-payment",
        json={
            "account_email": "bigagency@example.com",
            "currency": "INR",
            "amount": 50000,
            "paid_on": "2026-12-01",
            "reference": "INV-7",
        },
    )
    assert r.status_code == 200
    assert any(
        c.reference == "manual:INV-7" and c.agency and c.net_minor == 5000000 for c in commissions()
    )

    # Suspending a partner signs them out.
    partner_client = TestClient(app_client.app, base_url=ORIGIN)
    partner_sign_in(partner_client, partner)
    r = app_client.patch(
        f"/api/admin/partners/{partner.id}",
        json={"status": "suspended"},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200
    assert partner_client.get("/api/partners/me").status_code == 401


def test_due_payouts_remind_the_owner_once() -> None:
    partner = make_partner(code="PATLEE")
    ws = _credited_account("a@example.com", partner)
    _pay(ws, "t:a1", 1500000, datetime(2026, 10, 10, tzinfo=UTC))
    with system_session() as db:
        close_months(db, datetime(2026, 11, 2, tzinfo=UTC))
        assert partners.remind_owner(db, datetime(2026, 12, 1, tzinfo=UTC)) == []  # not due yet
        db.commit()
    with system_session() as db:
        reminder = partners.remind_owner(db, datetime(2026, 12, 15, tzinfo=UTC))
        db.commit()
        assert partners.remind_owner(db, datetime(2026, 12, 16, tzinfo=UTC)) == []
    assert all(m.kind == "owner_partner_due" for m in reminder)
