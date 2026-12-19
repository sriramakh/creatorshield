"""Accounts: workspace isolation, sign-in (Google, emailed link, pilot password), Razorpay webhooks,
plan usage and the admin page. No real Google, Razorpay or email service is called."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import shutil
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError

from app.accounts import create_customer, create_session, create_trial, find_user
from app.auth import SESSION_COOKIE_SECURE, hash_password
from app.billing.usage import cycle_window, reserve_review
from app.config import get_settings
from app.models import (
    AiUsage,
    Analysis,
    AnalysisStat,
    AuthSession,
    BillingEvent,
    BrandBrief,
    PaidLookup,
    UsageEvent,
    User,
    Workspace,
)
from app.notify import Email
from app.tenancy import DEFAULT_WORKSPACE_ID, bind_workspace, system_session, workspace_session

ORIGIN = "https://testserver"
SECRET = "whsec_test_secret"
PILOT = ("pilot-agency", "pilot password 123")
MONTHLY = "plan_U7I06snOVIN9th"


# ------------------------------------------------------------------------------- fixtures


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> list[Email]:
    sent: list[Email] = []
    for target in (
        "app.api.billing.send_all",
        "app.api.auth_routes.send_all",
        "app.api.routes.send_all",
    ):
        monkeypatch.setattr(target, lambda messages, _s=sent: _s.extend(messages))
    return sent


@pytest.fixture
def app_client(monkeypatch: pytest.MonkeyPatch, outbox: list[Email]) -> Iterator[TestClient]:
    """The real app with login required, Google + email sign-in and the Razorpay webhook on."""
    for key, value in {
        "REQUIRE_LOGIN": "true",
        "FRONTEND_URL": ORIGIN,
        "API_PUBLIC_URL": ORIGIN,
        "PILOT_USERNAME": PILOT[0],
        "PILOT_PASSWORD_HASH": hash_password(PILOT[1]),
        "EMAIL_PROVIDER": "resend",
        "RESEND_API_KEY": "re_test",
        "RAZORPAY_WEBHOOK_SECRET": SECRET,
        "ADMIN_EMAILS": '["owner@caegis.club"]',
        "OWNER_NOTIFY_EMAILS": '["owner@caegis.club"]',
    }.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    from app.jobs import get_redis
    from app.main import create_app

    redis = get_redis()
    # Sign-in rate limits left in Redis by earlier runs.
    for key in redis.scan_iter("creatorshield:ratelimit:*"):
        redis.delete(key)

    with TestClient(create_app(), base_url=ORIGIN) as client:
        yield client
    get_settings.cache_clear()


def sign_in(client: TestClient, workspace_id: uuid.UUID, user_id: uuid.UUID | None = None) -> None:
    with system_session() as db:
        token = create_session(db, workspace_id, "email" if user_id else "password", user_id)
        db.commit()
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_SECURE, token)


def customer(email: str, **ws_fields: Any) -> tuple[uuid.UUID, uuid.UUID]:
    with system_session() as db:
        user = create_customer(db, email)
        ws = db.get(Workspace, user.workspace_id)
        assert ws is not None
        for k, v in ws_fields.items():
            setattr(ws, k, v)
        db.commit()
        return ws.id, user.id


def post(client: TestClient, path: str, **kwargs: Any) -> httpx.Response:
    return client.post(path, headers={"Origin": ORIGIN}, **kwargs)


def deliver(
    client: TestClient, payload: dict[str, Any], event_id: str | None = None
) -> httpx.Response:
    body = json.dumps(payload).encode()
    signature = hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    return client.post(
        "/api/billing/razorpay/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": signature,
            "X-Razorpay-Event-Id": event_id or f"evt_{uuid.uuid4().hex[:14]}",
        },
    )


def sub_event(
    event: str,
    *,
    sub_id: str = "sub_A1",
    email: str | None = "maya@example.com",
    pay_id: str | None = "pay_1",
    start: int | None = None,
    end: int | None = None,
    plan_id: str = MONTHLY,
) -> dict[str, Any]:
    now = int(time.time())
    payload: dict[str, Any] = {
        "subscription": {
            "entity": {
                "id": sub_id,
                "plan_id": plan_id,
                "status": event.split(".")[1],
                "start_at": start or now,
                "current_start": start or now,
                "current_end": end or now + 30 * 86400,
            }
        }
    }
    if pay_id:
        payload["payment"] = {
            "entity": {
                "id": pay_id,
                "amount": 599900,
                "currency": "INR",
                "email": email,
                "contact": "+919800000000",
                "invoice_id": "inv_1",
            }
        }
    return {"entity": "event", "event": event, "payload": payload, "created_at": now}


def token_from(message: Email) -> str:
    assert message.action_url and "#token=" in message.action_url
    return message.action_url.split("#token=", 1)[1]


# ------------------------------------------------------------------------------- isolation


def test_workspaces_cannot_see_or_change_each_others_data(app_client: TestClient) -> None:
    ws_a, user_a = customer("a@example.com")
    ws_b, user_b = customer("b@example.com")
    sign_in(app_client, ws_a, user_a)
    created = post(
        app_client,
        "/api/briefs",
        json={"name": "Spring launch", "brand": "Northlight", "must_say": ["#ad"]},
    )
    assert created.status_code == 201, created.text
    brief_id = created.json()["id"]
    assert (
        app_client.put(
            "/api/settings", json={"display_name": "Maya"}, headers={"Origin": ORIGIN}
        ).status_code
        == 200
    )
    with workspace_session(ws_a) as db:
        analysis = Analysis(
            expires_at=datetime.now(UTC) + timedelta(days=1),
            platform="instagram_reels",
            language="en",
            file_ext=".mp4",
            content_type="video/mp4",
            size_bytes=1,
            status="done",
        )
        db.add(analysis)
        db.commit()
        aid = analysis.id

    sign_in(app_client, ws_b, user_b)
    assert app_client.get("/api/briefs").json() == []
    assert app_client.get(f"/api/analyses/{aid}").status_code == 404
    assert app_client.get("/api/analyses").json() == []
    assert (
        app_client.delete(f"/api/briefs/{brief_id}", headers={"Origin": ORIGIN}).status_code == 404
    )
    assert app_client.get("/api/settings").json()["display_name"] == ""

    sign_in(app_client, ws_a, user_a)
    assert [b["id"] for b in app_client.get("/api/briefs").json()] == [brief_id]
    assert app_client.get(f"/api/analyses/{aid}").status_code == 200
    assert app_client.get("/api/settings").json()["display_name"] == "Maya"


def test_the_database_refuses_rows_for_another_workspace() -> None:
    ws_a, _ = customer("a@example.com")
    ws_b, _ = customer("b@example.com")
    with workspace_session(ws_a) as db:
        db.add(BrandBrief(name="mine", brand="", spec={}))
        db.commit()
    with workspace_session(ws_b) as db:
        with pytest.raises(DBAPIError, match="row-level security"):
            db.execute(
                text(
                    "INSERT INTO brand_briefs "
                    "(id, created_at, updated_at, name, brand, spec, workspace_id) "
                    "VALUES (gen_random_uuid(), now(), now(), 'x', '', '{}', :ws)"
                ),
                {"ws": str(ws_a)},
            )
        db.rollback()
        assert db.scalar(select(func.count()).select_from(BrandBrief)) == 0
        # An update of every row only reaches this workspace's rows.
        db.execute(text("UPDATE brand_briefs SET name = 'pwned'"))
        db.commit()
    with workspace_session(ws_a) as db:
        assert db.scalar(select(BrandBrief.name)) == "mine"


def test_a_session_without_a_workspace_sees_no_customer_data() -> None:
    from app.db import get_sessionmaker

    with workspace_session(DEFAULT_WORKSPACE_ID) as db:
        db.add(BrandBrief(name="pilot", brand="", spec={}))
        db.commit()
    with get_sessionmaker()() as raw:
        bind_workspace(raw, None)
        assert raw.scalar(select(func.count()).select_from(BrandBrief)) == 0
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(BrandBrief)) == 1


# ------------------------------------------------------------------------------- sign-in


def test_pages_redirect_to_login_and_the_api_answers_401(app_client: TestClient) -> None:
    r = app_client.get(
        "/auth/verify",
        headers={
            "Accept": "text/html",
            "X-Forwarded-Uri": "/reviews?x=1",
            "X-Forwarded-Method": "GET",
        },
        follow_redirects=False,
    )
    assert r.status_code == 302 and r.headers["location"] == "/login?next=%2Freviews%3Fx%3D1"
    r = app_client.get("/api/analyses")
    assert r.status_code == 401 and "www-authenticate" not in r.headers
    assert app_client.get("/api/auth/options").json() == {
        "google": True,
        "email": True,
        "password": True,
        "signup": True,
    }


def test_pilot_password_sign_in_uses_the_pilot_workspace(app_client: TestClient) -> None:
    assert (
        post(
            app_client, "/api/auth/password", json={"username": PILOT[0], "password": "nope"}
        ).status_code
        == 401
    )
    r = post(app_client, "/api/auth/password", json={"username": PILOT[0], "password": PILOT[1]})
    assert r.status_code == 200
    assert (
        "httponly" in r.headers["set-cookie"].lower()
        and "secure" in r.headers["set-cookie"].lower()
    )
    me = app_client.get("/api/auth/me").json()
    assert me["workspace"]["id"] == str(DEFAULT_WORKSPACE_ID) and me["method"] == "password"
    assert me["user"] is None and me["is_admin"] is False
    # Cross-site sign-in posts are refused.
    assert (
        app_client.post(
            "/api/auth/password",
            json={"username": PILOT[0], "password": PILOT[1]},
            headers={"Origin": "https://evil.example"},
        ).status_code
        == 403
    )
    post(app_client, "/api/auth/logout")
    assert app_client.get("/api/auth/me").status_code == 401


def test_emailed_sign_in_link_works_once(app_client: TestClient, outbox: list[Email]) -> None:
    customer("maya@example.com")
    assert post(app_client, "/api/auth/email", json={"email": "nobody@example.com"}).json() == {
        "sent": True
    }
    # Same answer on the page (it cannot be used to find accounts); the address gets a sign-up
    # link instead of a sign-in link.
    (signup,) = outbox
    assert signup.to == "nobody@example.com" and signup.kind == "signup_link"
    outbox.clear()
    assert post(app_client, "/api/auth/email", json={"email": "Maya@Example.com"}).json() == {
        "sent": True
    }
    (message,) = outbox
    assert message.to == "maya@example.com" and message.kind == "login_link"
    token = token_from(message)
    outbox.clear()
    assert post(app_client, "/api/auth/email/verify", json={"token": token}).status_code == 200
    assert app_client.get("/api/auth/me").json()["user"]["email"] == "maya@example.com"
    assert [m.kind for m in outbox] == ["welcome_signin"]
    app_client.cookies.clear()
    assert post(app_client, "/api/auth/email/verify", json={"token": token}).status_code == 400


class FakeGoogle:
    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}

    def client(self) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            form = parse_qs(request.content.decode())
            assert form["code_verifier"][0] and form["client_secret"][0] == "test-google-secret"
            payload = (
                base64.urlsafe_b64encode(json.dumps(self.claims).encode()).decode().rstrip("=")
            )
            return httpx.Response(200, json={"id_token": f"e30.{payload}.sig", "access_token": "x"})

        return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def google(monkeypatch: pytest.MonkeyPatch) -> FakeGoogle:
    fake = FakeGoogle()
    monkeypatch.setattr("app.api.auth_routes.get_http_client", fake.client)
    return fake


def google_sign_in(
    client: TestClient, google: FakeGoogle, email: str, **overrides: Any
) -> httpx.Response:
    start = client.get("/api/auth/google/start?next=/briefs", follow_redirects=False)
    assert start.status_code == 303
    query = parse_qs(urlsplit(start.headers["location"]).query)
    assert query["scope"] == ["openid email profile"] and query["code_challenge_method"] == ["S256"]
    google.claims = {
        "iss": "https://accounts.google.com",
        "aud": "test-google-client",
        "exp": time.time() + 600,
        "nonce": query["nonce"][0],
        "email": email,
        "email_verified": True,
        "sub": f"g-{email}",
        "name": "Maya",
        **overrides,
    }
    return client.get(
        f"/api/auth/google/callback?code=abc&state={query['state'][0]}", follow_redirects=False
    )


def test_google_sign_in_for_customers_and_admins(
    app_client: TestClient, google: FakeGoogle, outbox: list[Email]
) -> None:
    r = google_sign_in(app_client, google, "stranger@example.com")
    assert r.headers["location"] == f"{ORIGIN}/briefs"
    me = app_client.get("/api/auth/me").json()
    assert me["workspace"]["plan"] == "trial" and me["usage"]["limit"] == 3
    assert me["usage"]["trial"] is True and me["is_admin"] is False
    assert sorted(m.kind for m in outbox) == ["owner_new_trial", "welcome_signin"]
    assert "3 video reviews" in next(m for m in outbox if m.kind == "welcome_signin").text
    outbox.clear()
    app_client.cookies.clear()

    ws, _ = customer("maya@example.com")
    r = google_sign_in(app_client, google, "maya@example.com")
    assert r.status_code == 303 and r.headers["location"] == f"{ORIGIN}/briefs"
    me = app_client.get("/api/auth/me").json()
    assert me["workspace"]["id"] == str(ws) and me["method"] == "google" and me["is_admin"] is False
    with system_session() as db:
        assert (
            db.scalar(select(User.google_sub).where(User.email == "maya@example.com"))
            == "g-maya@example.com"
        )

    assert [(m.to, m.kind) for m in outbox] == [("maya@example.com", "welcome_signin")]
    assert "Hi Maya," in outbox[0].text and "Your plan:" in outbox[0].text

    app_client.cookies.clear()
    r = google_sign_in(app_client, google, "owner@caegis.club")
    assert r.headers["location"] == f"{ORIGIN}/briefs"
    me = app_client.get("/api/auth/me").json()
    assert me["is_admin"] is True and me["workspace"]["id"] == str(DEFAULT_WORKSPACE_ID)
    assert outbox[-1].to == "owner@caegis.club" and outbox[-1].kind == "welcome_signin"


def test_welcome_email_is_sent_once(app_client: TestClient, outbox: list[Email]) -> None:
    from app.api.auth_routes import welcome_email
    from app.config import get_settings
    from app.models import EmailLog

    _, user_id = customer("maya@example.com")
    with system_session() as db:
        user = db.get(User, user_id)
        assert user is not None
        assert welcome_email(db, user, get_settings()) is not None
        db.add(EmailLog(to=user.email, kind="welcome_signin", subject="x", status="failed"))
        db.flush()
        assert welcome_email(db, user, get_settings()) is not None  # a failed send is retried
        db.add(EmailLog(to=user.email, kind="welcome", subject="x", status="sent"))  # paid welcome
        db.flush()
        assert welcome_email(db, user, get_settings()) is None
        db.commit()


def test_an_administrator_can_sign_in_by_email_first(
    app_client: TestClient, outbox: list[Email]
) -> None:
    post(app_client, "/api/auth/email", json={"email": "owner@caegis.club"})
    (message,) = outbox
    assert message.kind == "login_link"
    assert (
        post(app_client, "/api/auth/email/verify", json={"token": token_from(message)}).status_code
        == 200
    )
    me = app_client.get("/api/auth/me").json()
    assert me["is_admin"] is True and me["workspace"]["id"] == str(DEFAULT_WORKSPACE_ID)


@pytest.mark.parametrize(
    "override",
    [
        {"aud": "someone-else"},
        {"nonce": "replayed"},
        {"email_verified": False},
        {"iss": "https://evil.example"},
        {"exp": time.time() - 3600},
    ],
)
def test_google_sign_in_rejects_bad_tokens(
    app_client: TestClient, google: FakeGoogle, override: dict
) -> None:
    customer("maya@example.com")
    r = google_sign_in(app_client, google, "maya@example.com", **override)
    assert r.headers["location"] == f"{ORIGIN}/login?error=google_failed"


def test_google_callback_needs_the_browser_that_started_it(
    app_client: TestClient, google: FakeGoogle
) -> None:
    customer("maya@example.com")
    start = app_client.get("/api/auth/google/start", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    app_client.cookies.clear()  # another browser: no binding cookie
    r = app_client.get(f"/api/auth/google/callback?code=abc&state={state}", follow_redirects=False)
    assert r.headers["location"] == f"{ORIGIN}/login?error=google_failed"


# ------------------------------------------------------------------------------- Razorpay


def test_webhook_rejects_bad_signatures(app_client: TestClient) -> None:
    body = json.dumps(sub_event("subscription.charged")).encode()
    r = app_client.post(
        "/api/billing/razorpay/webhook", content=body, headers={"X-Razorpay-Signature": "00"}
    )
    assert r.status_code == 400
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 0


def test_first_payment_creates_an_account_once(app_client: TestClient, outbox: list[Email]) -> None:
    end = int(time.time()) + 30 * 86400
    assert (
        deliver(app_client, sub_event("subscription.activated", end=end), "evt_1").status_code
        == 200
    )
    assert (
        deliver(app_client, sub_event("subscription.charged", end=end), "evt_2").status_code == 200
    )
    assert (
        deliver(app_client, sub_event("subscription.charged", end=end), "evt_2").status_code == 200
    )  # repeat
    kinds = sorted(m.kind for m in outbox)
    assert kinds == ["owner_new_subscriber", "welcome"], kinds
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == "maya@example.com"))
        assert user is not None
        ws = db.get(Workspace, user.workspace_id)
        assert ws is not None and ws.plan == "creator_monthly" and ws.review_limit == 100
        assert ws.paid_until is not None
        expected = datetime.fromtimestamp(end, UTC) + timedelta(days=3)
        assert abs((ws.paid_until - expected).total_seconds()) < 5
        assert db.scalar(select(func.count()).select_from(BillingEvent)) == 2

    welcome = next(m for m in outbox if m.kind == "welcome")
    assert (
        post(app_client, "/api/auth/email/verify", json={"token": token_from(welcome)}).status_code
        == 200
    )
    me = app_client.get("/api/auth/me").json()
    assert me["workspace"]["plan"] == "creator_monthly"
    assert me["usage"]["used"] == 0 and me["usage"]["limit"] == 100 and me["usage"]["open"] is True


def test_renewal_cancellation_and_end_of_access(
    app_client: TestClient, outbox: list[Email]
) -> None:
    now = int(time.time())
    deliver(app_client, sub_event("subscription.charged", pay_id="pay_1", end=now + 30 * 86400))
    outbox.clear()
    deliver(
        app_client,
        sub_event("subscription.charged", pay_id="pay_2", start=now, end=now + 60 * 86400),
    )
    assert [m.kind for m in outbox] == ["owner_payment"]  # renewal: owner told, no customer email
    with system_session() as db:
        ws = db.scalar(select(Workspace).where(Workspace.plan == "creator_monthly"))
        assert ws is not None and ws.paid_until is not None
        assert ws.paid_until > datetime.now(UTC) + timedelta(days=60)
    outbox.clear()
    deliver(app_client, sub_event("subscription.cancelled", pay_id=None))
    assert sorted(m.kind for m in outbox) == [
        "owner_subscription_cancelled",
        "subscription_cancelled",
    ]
    with system_session() as db:
        ws = db.scalar(select(Workspace).where(Workspace.plan == "creator_monthly"))
        assert ws is not None and ws.status == "cancelled"
        user = db.scalar(select(User).where(User.workspace_id == ws.id))
        assert user is not None
        ws_id, user_id = ws.id, user.id
    # Still usable until the paid period ends ...
    sign_in(app_client, ws_id, user_id)
    assert app_client.get("/api/auth/me").json()["usage"]["open"] is True
    # ... then new reviews are refused with a clear message.
    with system_session() as db:
        ws = db.get(Workspace, ws_id)
        assert ws is not None
        ws.paid_until = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    with workspace_session(ws_id) as db, pytest.raises(HTTPException) as exc:
        reserve_review(db, uuid.uuid4())
    assert exc.value.status_code == 402 and "Renew" in exc.value.detail


def test_one_time_payment_and_unmatched_amounts(
    app_client: TestClient, outbox: list[Email]
) -> None:
    payment = {
        "id": "pay_once",
        "amount": 599900,
        "currency": "INR",
        "email": "raj@example.com",
        "status": "captured",
    }
    deliver(app_client, {"event": "payment.captured", "payload": {"payment": {"entity": payment}}})
    with system_session() as db:
        user = db.scalar(select(User).where(User.email == "raj@example.com"))
        assert user is not None
        ws = db.get(Workspace, user.workspace_id)
        assert ws is not None and ws.plan == "creator_month_pass" and ws.paid_until is not None
        assert timedelta(days=29) < ws.paid_until - datetime.now(UTC) < timedelta(days=31)
    outbox.clear()
    odd = {**payment, "id": "pay_odd", "amount": 12300, "email": "who@example.com"}
    deliver(app_client, {"event": "payment.captured", "payload": {"payment": {"entity": odd}}})
    assert [m.kind for m in outbox] == ["owner_unmatched_payment"]
    with system_session() as db:
        assert db.scalar(select(User).where(User.email == "who@example.com")) is None


def test_a_payment_never_changes_the_pilot_workspace(
    app_client: TestClient, outbox: list[Email]
) -> None:
    with system_session() as db:
        db.add(
            User(
                email="owner@caegis.club",
                workspace_id=DEFAULT_WORKSPACE_ID,
                role="owner",
                is_admin=True,
            )
        )
        db.commit()
    deliver(app_client, sub_event("subscription.charged", email="owner@caegis.club"))
    assert [m.kind for m in outbox] == ["owner_payment_pilot_email"]
    with system_session() as db:
        pilot = db.get(Workspace, DEFAULT_WORKSPACE_ID)
        assert pilot is not None and pilot.plan == "pilot" and pilot.review_limit is None


# ------------------------------------------------------------------------------- usage


def test_limit_alerts_and_the_last_review_race() -> None:
    ws_id, _ = customer(
        "maya@example.com", review_limit=5, cycle_anchor=datetime.now(UTC) - timedelta(days=2)
    )
    sent: list[str] = []
    for _ in range(5):
        with workspace_session(ws_id) as db:
            sent += [m.kind for m in reserve_review(db, uuid.uuid4())]
            db.commit()
    # 80% of 5 is the 4th review, 100% the 5th; each alert goes to the customer and the owner list
    # once.
    assert sent == ["usage_80", "usage_100"]
    with workspace_session(ws_id) as db, pytest.raises(HTTPException) as exc:
        reserve_review(db, uuid.uuid4())
    assert exc.value.status_code == 402 and "used all 5 reviews" in exc.value.detail
    with system_session() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(UsageEvent).where(UsageEvent.workspace_id == ws_id)
            )
            == 5
        )


def test_upload_over_the_limit_is_refused_before_storing(
    app_client: TestClient, sample_promo_en: Path
) -> None:
    ws_id, user_id = customer("maya@example.com", review_limit=0)
    sign_in(app_client, ws_id, user_id)
    with sample_promo_en.open("rb") as fh:
        r = post(
            app_client,
            "/api/analyses",
            files={"file": ("v.mp4", fh, "video/mp4")},
            data={"platform": "instagram_reels", "language": "en"},
        )
    assert r.status_code == 402 and "used all 0 reviews" in r.json()["detail"]
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(Analysis)) == 0


def test_usage_cycles_follow_the_first_payment() -> None:
    anchor = datetime(2026, 1, 31, 10, 0, tzinfo=UTC)
    assert cycle_window(anchor, datetime(2026, 2, 15, tzinfo=UTC)) == (
        anchor,
        datetime(2026, 2, 28, 10, 0, tzinfo=UTC),
    )
    start, end = cycle_window(anchor, datetime(2026, 3, 30, 12, 0, tzinfo=UTC))
    # Cycles keep the anchor's day where the month has it (31 Jan -> 28 Feb -> 31 Mar).
    assert start == datetime(2026, 2, 28, 10, 0, tzinfo=UTC) and end == datetime(
        2026, 3, 31, 10, 0, tzinfo=UTC
    )
    assert cycle_window(None, datetime(2026, 5, 9, tzinfo=UTC))[0] == datetime(
        2026, 5, 1, tzinfo=UTC
    )


# ------------------------------------------------------------------------------- admin


def test_admin_page_and_account_controls(app_client: TestClient, outbox: list[Email]) -> None:
    ws_id, user_id = customer("maya@example.com", review_limit=100)
    sign_in(app_client, ws_id, user_id)
    assert app_client.get("/api/admin/accounts").status_code == 403
    with system_session() as db:
        admin = User(
            email="owner@caegis.club",
            workspace_id=DEFAULT_WORKSPACE_ID,
            role="owner",
            is_admin=True,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id
    sign_in(app_client, DEFAULT_WORKSPACE_ID, admin_id)
    accounts = app_client.get("/api/admin/accounts").json()
    assert {a["users"][0]["email"] for a in accounts if a["users"]} >= {"maya@example.com"}
    created = post(
        app_client, "/api/admin/accounts", json={"email": "comp@example.com", "days": 14}
    )
    assert created.status_code == 201 and [m.kind for m in outbox] == ["invite"]
    assert (
        post(app_client, "/api/admin/accounts", json={"email": "comp@example.com"}).status_code
        == 409
    )
    r = app_client.patch(
        f"/api/admin/accounts/{ws_id}", json={"status": "suspended"}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 200
    with system_session() as db:
        assert (
            db.scalar(
                select(func.count()).select_from(AuthSession).where(AuthSession.user_id == user_id)
            )
            == 0
        )
    activity = app_client.get("/api/admin/activity").json()
    assert "billing_events" in activity and "emails" in activity


def _owner() -> uuid.UUID:
    with system_session() as db:
        admin = User(
            email="owner@caegis.club",
            workspace_id=DEFAULT_WORKSPACE_ID,
            role="owner",
            is_admin=True,
        )
        db.add(admin)
        db.commit()
        return admin.id


def test_admin_usage_reports_activity_cost_and_storage_per_account(
    app_client: TestClient,
) -> None:
    maya, maya_user = customer("maya@example.com", plan="trial", review_limit=3)
    ravi, _ = customer("ravi@example.com")
    now = datetime.now(UTC)
    live, gone = uuid.uuid4(), uuid.uuid4()
    folder = get_settings().storage_dir / "analyses" / str(live)
    (folder / "frames").mkdir(parents=True)
    (folder / "video-work.mp4").write_bytes(b"v" * 3000)
    (folder / "frames" / "F1.jpg").write_bytes(b"f" * 500)
    try:
        with system_session() as db:
            db.add_all(
                [
                    Analysis(
                        id=live,
                        workspace_id=maya,
                        expires_at=now + timedelta(hours=72),
                        status="completed",
                        platform="tiktok",
                        language="en",
                        caption="private caption",
                        file_ext=".mp4",
                        content_type="video/mp4",
                        size_bytes=9_000_000,  # as uploaded; the disk holds a smaller copy
                        readiness_verdict="fix_first",
                        duration_seconds=17.0,
                    ),
                    # Maya's second review was deleted by retention: only its outcome is left.
                    AnalysisStat(
                        analysis_id=gone,
                        workspace_id=maya,
                        created_at=now,
                        platform="instagram_reels",
                        verdict="review",
                    ),
                    UsageEvent(workspace_id=maya, analysis_id=live, kind="review"),
                    UsageEvent(workspace_id=maya, analysis_id=gone, kind="review"),
                    UsageEvent(workspace_id=maya, analysis_id=live, kind="chat"),
                    UsageEvent(workspace_id=maya, analysis_id=live, kind="chat"),
                    UsageEvent(workspace_id=ravi, analysis_id=None, kind="review"),
                    UsageEvent(  # before the period
                        workspace_id=ravi, kind="review", created_at=now - timedelta(days=40)
                    ),
                    AiUsage(
                        workspace_id=maya, analysis_id=live, kind="review", model="m", cost_usd=0.05
                    ),
                    AiUsage(
                        workspace_id=maya, analysis_id=gone, kind="review", model="m", cost_usd=0.03
                    ),
                    AiUsage(
                        workspace_id=maya, analysis_id=live, kind="chat", model="m", cost_usd=0.001
                    ),
                    AiUsage(workspace_id=ravi, kind="review", model="new", cost_usd=None),
                    PaidLookup(
                        workspace_id=ravi,
                        service="music_id",
                        provider="audd",
                        est_cost_usd=0.005,
                        cache_key="k",
                    ),
                ]
            )
            db.commit()

        sign_in(app_client, maya, maya_user)
        assert app_client.get("/api/admin/usage").status_code == 403
        sign_in(app_client, DEFAULT_WORKSPACE_ID, _owner())
        r = app_client.get("/api/admin/usage", params={"days": 7, "tz_offset": 330})
        assert r.status_code == 200, r.text
        assert "private caption" not in r.text
        data = r.json()

        totals = data["totals"]
        assert (totals["reviews"], totals["questions"], totals["signups"]) == (3, 2, 3)
        assert totals["cost_usd"] == pytest.approx(0.086) and totals["unpriced_calls"] == 1
        assert totals["storage_bytes"] >= 3500 and data["disk"]["total_bytes"] > 0
        assert len(data["by_day"]) == 7
        assert data["by_day"][-1]["date"] == (now + timedelta(minutes=330)).date().isoformat()
        assert data["by_day"][-1]["cost_usd"] == pytest.approx(0.086)

        rows = {a["who"]: a for a in data["accounts"]}
        m = rows["maya@example.com"]
        assert (m["reviews"], m["questions"], m["storage_bytes"], m["videos"]) == (2, 2, 3500, 1)
        assert m["cost_usd"] == pytest.approx(0.081)
        assert m["cost_per_review_usd"] == pytest.approx(0.04)
        assert m["allowance"]["used"] == 2 and m["next_delete_at"] and m["last_seen_at"]
        other = rows["ravi@example.com"]
        assert other["reviews"] == 1 and other["lookup_cost_usd"] == 0.005
        assert other["cost_per_review_usd"] is None and other["last_seen_at"] is None

        mine = app_client.get("/api/admin/usage", params={"account": str(maya)}).json()["activity"]
        assert {a["who"] for a in mine} == {"maya@example.com"}
        assert sorted(a["type"] for a in mine) == ["questions", "review", "review", "signup"]
        asked = next(a for a in mine if a["type"] == "questions")
        assert asked["count"] == 2 and asked["cost_usd"] == 0.001
        outcome = {a["platform"]: a["verdict"] for a in mine if a["type"] == "review"}
        assert outcome == {"tiktok": "fix_first", "instagram_reels": "review"}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ------------------------------------------------------------------------------- the worker


def _upload_and_process(client: TestClient, video: Path) -> dict[str, Any]:
    with video.open("rb") as fh:
        r = post(
            client,
            "/api/analyses",
            files={"file": ("v.mp4", fh, "video/mp4")},
            data={"platform": "instagram_reels", "language": "en", "client_label": "Client A"},
        )
    assert r.status_code == 202, r.text
    detail = client.get(f"/api/analyses/{r.json()['id']}")  # processed inline in tests
    assert detail.status_code == 200
    return detail.json()


def test_reviews_are_processed_inside_their_workspace(
    app_client: TestClient, sample_promo_en: Path
) -> None:
    ws_a, user_a = customer("a@example.com", review_limit=10)
    ws_b, user_b = customer("b@example.com", review_limit=10)
    sign_in(app_client, ws_a, user_a)
    first = _upload_and_process(app_client, sample_promo_en)
    assert first["status"] == "completed" and first["findings"]
    with system_session() as db:
        owners = set(db.scalars(text("SELECT DISTINCT workspace_id FROM findings")).all())
        assert owners == {ws_a}
        assert app_client.get("/api/auth/me").json()["usage"]["used"] == 1
    second = _upload_and_process(app_client, sample_promo_en)
    matches_a = (second.get("provenance") or {}).get("catalogue", {}).get("matches") or []
    assert matches_a, "the same workspace's repost is found"

    # Another customer uploading the same file is never matched against workspace A's catalogue.
    sign_in(app_client, ws_b, user_b)
    third = _upload_and_process(app_client, sample_promo_en)
    assert (third.get("provenance") or {}).get("catalogue", {}).get("matches") in (None, [])
    assert app_client.get("/api/auth/me").json()["usage"]["used"] == 1


def test_cli_prints_a_sign_in_link_and_lists_accounts(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from app import cli

    customer("maya@example.com", review_limit=100)
    assert cli.main(["cli", "login-link", "Maya@Example.com"]) == 0
    link = capsys.readouterr().out.strip()
    assert "/login/verify#token=" in link
    assert cli.main(["cli", "login-link", "nobody@example.com"]) == 1
    monkeypatch.setenv("ADMIN_EMAILS", '["owner@caegis.club"]')
    get_settings.cache_clear()
    try:
        assert cli.main(["cli", "login-link", "owner@caegis.club"]) == 0
    finally:
        get_settings.cache_clear()
    with system_session() as db:
        admin = db.scalar(select(User).where(User.email == "owner@caegis.club"))
        assert admin is not None and admin.is_admin and admin.workspace_id == DEFAULT_WORKSPACE_ID
    capsys.readouterr()
    assert cli.main(["cli", "accounts"]) == 0
    assert "maya@example.com" in capsys.readouterr().out


def test_admin_can_resend_a_sign_in_link(app_client: TestClient, outbox: list[Email]) -> None:
    ws_id, _ = customer("maya@example.com", review_limit=100)
    with system_session() as db:
        admin = User(
            email="owner@caegis.club",
            workspace_id=DEFAULT_WORKSPACE_ID,
            role="owner",
            is_admin=True,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id
    sign_in(app_client, DEFAULT_WORKSPACE_ID, admin_id)
    r = post(app_client, f"/api/admin/accounts/{ws_id}/send-link")
    assert r.status_code == 200 and r.json() == {"sent": 1}
    (message,) = outbox
    assert message.to == "maya@example.com" and message.kind == "admin_login_link"
    assert (
        post(app_client, "/api/auth/email/verify", json={"token": token_from(message)}).status_code
        == 200
    )


def test_email_sign_up_starts_a_free_trial(app_client: TestClient, outbox: list[Email]) -> None:

    post(app_client, "/api/auth/email", json={"email": "New@Example.com"})
    (message,) = outbox
    assert message.kind == "signup_link" and message.to == "new@example.com"
    with system_session() as db:  # nothing is created until the link is opened
        assert find_user(db, "new@example.com") is None
    token = token_from(message)
    assert token.startswith("su.")
    outbox.clear()
    assert post(app_client, "/api/auth/email/verify", json={"token": token}).status_code == 200
    me = app_client.get("/api/auth/me").json()
    assert me["user"]["email"] == "new@example.com" and me["workspace"]["plan"] == "trial"
    assert me["usage"] == {**me["usage"], "used": 0, "limit": 3, "trial": True, "open": True}
    assert sorted(m.kind for m in outbox) == ["owner_new_trial", "welcome_signin"]
    app_client.cookies.clear()
    assert post(app_client, "/api/auth/email/verify", json={"token": token}).status_code == 400

    # Three reviews in total (not per month), then a 402 that says how to subscribe.
    with system_session() as db:
        user = find_user(db, "new@example.com")
        assert user is not None
        ws_id = user.workspace_id
        ws = db.get(Workspace, ws_id)
        assert ws is not None
        ws.created_at = datetime.now(UTC) - timedelta(days=70)  # a trial spans months
        db.commit()
    sent: list[str] = []
    for _ in range(3):
        with workspace_session(ws_id) as db:
            sent += [m.kind for m in reserve_review(db, uuid.uuid4())]
            db.commit()
    assert sent == ["trial_used", "owner_trial_used"]
    with workspace_session(ws_id) as db, pytest.raises(HTTPException) as exc:
        reserve_review(db, uuid.uuid4())
    assert exc.value.status_code == 402 and "3 free reviews" in exc.value.detail


def test_without_trials_an_unknown_address_is_told_how_to_subscribe(
    app_client: TestClient, outbox: list[Email], google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TRIAL_REVIEWS", "0")
    get_settings.cache_clear()
    assert app_client.get("/api/auth/options").json()["signup"] is False
    post(app_client, "/api/auth/email", json={"email": "nobody@example.com"})
    (message,) = outbox
    assert message.kind == "no_account" and message.action_url
    assert "pricing" in message.action_url
    r = google_sign_in(app_client, google, "stranger@example.com")
    assert r.headers["location"] == f"{ORIGIN}/login?error=no_account"


def test_paying_upgrades_a_trial_account_in_place(
    app_client: TestClient, outbox: list[Email]
) -> None:
    with system_session() as db:
        user = create_trial(db, "maya@example.com")
        db.commit()
        ws_id = user.workspace_id
    end = int(time.time()) + 30 * 86400
    assert (
        deliver(app_client, sub_event("subscription.activated", end=end), "evt_t").status_code
        == 200
    )
    with system_session() as db:
        ws = db.get(Workspace, ws_id)
        assert ws is not None and ws.plan == "creator_monthly" and ws.review_limit == 100
        assert ws.cycle_anchor is not None and ws.paid_until is not None
        assert db.scalar(select(func.count()).select_from(Workspace)) == 2  # pilot + maya
    kinds = sorted(m.kind for m in outbox)
    assert kinds == ["owner_new_subscriber", "welcome"], kinds
    welcome = next(m for m in outbox if m.kind == "welcome")
    assert welcome.subject == "Your Caegis subscription is active"
    owner = next(m for m in outbox if m.kind == "owner_new_subscriber")
    assert "from free trial" in owner.subject
