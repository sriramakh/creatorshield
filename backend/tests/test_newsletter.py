"""Weekly newsletter: schedule, the week's articles per market, sending once per person, the
unsubscribe link (including one-click from mail apps), the Settings switch and the admin page.
No real email or website is called: the feed and the email provider are replaced."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import newsletter
from app.config import get_settings
from app.models import NewsletterDelivery, NewsletterIssue, User, WorkspaceSettings
from app.newsletter import (
    Article,
    due_week,
    for_markets,
    next_week,
    parse_feed,
    run_newsletter,
    send_time,
    week_articles,
)
from app.notify import Email
from app.tenancy import DEFAULT_WORKSPACE_ID, system_session
from tests.test_accounts import (  # noqa: F401  (fixtures)
    ORIGIN,
    app_client,
    customer,
    outbox,
    post,
    sign_in,
)

# Monday 14 December 2026, 9:00 in India = 03:30 UTC.
MONDAY = date(2026, 12, 14)
SEND = datetime(2026, 12, 14, 3, 30, tzinfo=UTC)

FEED = {
    "version": "https://jsonfeed.org/version/1.1",
    "items": [
        {
            "id": "1",
            "url": "https://caegis.club/in/blog/affiliate-links-india",
            "title": "Affiliate links in India: when your post needs #Ad",
            "summary": "ASCI's rules for links and codes.",
            "date_published": "2026-12-13",
            "_caegis": {"market": "in", "kicker": "India · ASCI guide"},
        },
        {
            "id": "2",
            "url": "https://caegis.club/blog/ftc-fake-reviews-rule-creators-brands",
            "title": "The FTC fake reviews rule",
            "summary": "What creators can't do.",
            "date_published": "2026-12-10",
            "_caegis": {"market": "global", "kicker": "US &amp; UK · FTC guide"},
        },
        {
            "id": "3",
            "url": "https://caegis.club/blog/older",
            "title": "Last week's article",
            "date_published": "2026-12-07",
        },
        {
            "id": "4",
            "url": "https://evil.example/blog/x",
            "title": "Not ours",
            "date_published": "2026-12-12",
        },
    ],
}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Email]:
    """Replaces the email provider and the website feed."""
    out: list[Email] = []

    def fake_send(message: Email, settings: Any = None) -> bool:
        out.append(message)
        return True

    monkeypatch.setattr(newsletter, "send", fake_send)
    monkeypatch.setattr("app.api.newsletter_routes.send", fake_send)
    monkeypatch.setattr(newsletter, "send_all", lambda messages: out.extend(messages))
    monkeypatch.setattr(
        newsletter, "fetch_articles", lambda settings=None: parse_feed(FEED, "https://caegis.club")
    )
    monkeypatch.setenv("NEWSLETTER_SEND_INTERVAL_SECONDS", "0")
    monkeypatch.setenv("OWNER_NOTIFY_EMAILS", '["owner@caegis.club"]')
    monkeypatch.setenv("FRONTEND_URL", ORIGIN)
    monkeypatch.setenv("API_PUBLIC_URL", ORIGIN)
    get_settings.cache_clear()
    yield out
    get_settings.cache_clear()


def switch_on() -> None:
    with system_session() as db:
        newsletter.state(db).enabled = True
        db.commit()


def set_markets(workspace_id: Any, markets: list[str]) -> None:
    with system_session() as db:
        db.add(WorkspaceSettings(workspace_id=workspace_id, default_markets=markets))
        db.commit()


def issue(week: date = MONDAY) -> NewsletterIssue:
    with system_session() as db:
        row = db.scalar(select(NewsletterIssue).where(NewsletterIssue.week == week))
        assert row is not None
        db.expunge(row)
        return row


def token_of(message: Email) -> str:
    link = next(line for line in message.text.splitlines() if line.startswith("Unsubscribe: "))
    return parse_qs(urlsplit(link.split(": ", 1)[1]).query)["t"][0]


def newsletters(messages: list[Email]) -> list[Email]:
    return [m for m in messages if m.kind == "newsletter"]


# ------------------------------------------------------------------------------- pure rules


def test_schedule_follows_the_weekday_hour_and_time_zone() -> None:
    settings = get_settings()
    assert send_time(MONDAY, settings) == SEND
    assert due_week(SEND - timedelta(minutes=1), settings) == MONDAY - timedelta(days=7)
    assert due_week(SEND, settings) == MONDAY
    assert due_week(SEND + timedelta(days=6), settings) == MONDAY
    assert next_week(SEND - timedelta(minutes=1), settings) == MONDAY
    assert next_week(SEND, settings) == MONDAY + timedelta(days=7)


def test_feed_articles_by_week_and_market() -> None:
    articles = parse_feed(FEED, "https://caegis.club")
    assert [a.title for a in articles if a.url.startswith("https://evil")] == []
    week = week_articles(articles, MONDAY)
    assert [a.market for a in week] == ["in", "global"]  # newest first; 7 Dec is last week's
    assert week[1].kicker == "US & UK · FTC guide"
    assert [a.market for a in for_markets(week, ["IN"])] == ["in"]
    assert [a.market for a in for_markets(week, ["US", "UK"])] == ["global"]
    assert len(for_markets(week, [])) == 2 and len(for_markets(week, ["IN", "UK"])) == 2


def test_the_email_has_tracked_links_and_one_click_unsubscribe() -> None:
    article = Article("https://caegis.club/blog/a", "A <title>", "Sum", MONDAY, "global", "US")
    message = newsletter.build_email(
        to="maya@example.com",
        name="Maya Rao",
        token="tok_" + "x" * 30,
        week=MONDAY,
        subject="Caegis weekly: A",
        note="Hello\n\nSecond paragraph",
        articles=[article],
        settings=get_settings(),
    )
    assert message.html and "A &lt;title&gt;" in message.html and "<title>" not in message.html
    assert "Hi Maya," in message.text and "utm_campaign=weekly-2026-12-14" in message.text
    headers = dict(message.headers)
    assert headers["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    assert (
        headers["List-Unsubscribe"].startswith("<")
        and "/api/newsletter/unsubscribe?t=" in (headers["List-Unsubscribe"])
    )


def test_a_long_week_shows_eight_articles_and_links_the_rest() -> None:
    many = [
        Article(f"https://caegis.club/in/blog/a{i}", f"Article {i}", "", MONDAY, "in")
        for i in range(11)
    ]
    message = newsletter.build_email(
        to="maya@example.com",
        name="",
        token="t" * 43,
        week=MONDAY,
        subject="s",
        note="",
        articles=many,
        settings=get_settings(),
    )
    assert "Article 7" in message.text and "Article 8" not in message.text
    assert "3 more on the blog: https://caegis.club/in/blog?utm_source=newsletter" in message.text
    assert message.text.startswith("Hi,")


# ------------------------------------------------------------------------------- sending


def test_nothing_is_sent_until_an_administrator_switches_it_on(sent: list[Email]) -> None:
    customer("maya@example.com")
    assert run_newsletter(SEND) == 0 and sent == []
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(NewsletterIssue)) == 0


def test_the_weekly_issue_goes_once_to_each_subscriber_with_their_markets(
    sent: list[Email],
) -> None:
    india_ws, _ = customer("maya@example.com")
    us_ws, _ = customer("sam@example.com")
    set_markets(india_ws, ["IN"])
    set_markets(us_ws, ["US"])
    gone_ws, gone_id = customer("gone@example.com")
    with system_session() as db:
        user = db.get(User, gone_id)
        assert user is not None
        user.newsletter = False
        db.commit()
    customer("blocked@example.com", status="suspended")
    switch_on()

    assert run_newsletter(SEND - timedelta(minutes=5)) == 0  # not yet time (last week: missed)
    assert run_newsletter(SEND + timedelta(minutes=10)) == 2
    mails = {m.to: m for m in newsletters(sent)}
    assert set(mails) == {"maya@example.com", "sam@example.com"}
    assert "Affiliate links in India" in mails["maya@example.com"].text
    assert "FTC" not in mails["maya@example.com"].text
    assert "The FTC fake reviews rule" in mails["sam@example.com"].text
    assert mails["maya@example.com"].subject.startswith("Caegis weekly: Affiliate links")
    row = issue()
    assert row.status == "sent" and row.sent_count == 2 and len(row.posts) == 2
    assert [m.kind for m in sent if m.to == "owner@caegis.club"] == ["newsletter_report"]

    # Later passes the same week send nothing more, even after a restart.
    assert run_newsletter(SEND + timedelta(hours=2)) == 0
    assert len(newsletters(sent)) == 2


def test_large_lists_go_out_in_batches_and_new_subscribers_join(
    sent: list[Email], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NEWSLETTER_BATCH", "2")
    get_settings.cache_clear()
    for i in range(3):
        customer(f"c{i}@example.com")
    switch_on()
    assert run_newsletter(SEND) == 2 and issue().status == "sending"
    customer("late@example.com")
    assert run_newsletter(SEND + timedelta(minutes=15)) == 2
    assert run_newsletter(SEND + timedelta(minutes=30)) == 0 and issue().status == "sent"
    assert len({m.to for m in newsletters(sent)}) == 4
    with system_session() as db:
        assert db.scalar(select(func.count()).select_from(NewsletterDelivery)) == 4


def test_quiet_weeks_and_missed_send_times_are_skipped(
    sent: list[Email], monkeypatch: pytest.MonkeyPatch
) -> None:
    customer("maya@example.com")
    switch_on()
    # Switched on two days after the send time: that week is skipped, not sent late.
    assert run_newsletter(SEND + timedelta(days=2)) == 0
    assert issue().status == "skipped" and sent == []
    # A week with no new articles and no note is skipped.
    monkeypatch.setattr(newsletter, "fetch_articles", lambda settings=None: [])
    nxt = MONDAY + timedelta(days=7)
    assert run_newsletter(send_time(nxt)) == 0 and issue(nxt).detail == "No new articles this week."


def test_a_feed_outage_retries_on_the_next_pass(
    sent: list[Email], monkeypatch: pytest.MonkeyPatch
) -> None:
    customer("maya@example.com")
    switch_on()

    def down(settings: Any = None) -> list[Article]:
        raise newsletter.FeedUnavailable("ConnectError")

    monkeypatch.setattr(newsletter, "fetch_articles", down)
    assert run_newsletter(SEND) == 0 and issue().status == "draft"
    monkeypatch.setattr(
        newsletter, "fetch_articles", lambda settings=None: parse_feed(FEED, "https://caegis.club")
    )
    assert run_newsletter(SEND + timedelta(minutes=15)) == 1


# ------------------------------------------------------------------------------- unsubscribing


def test_the_unsubscribe_link_and_one_click_from_mail_apps(
    app_client: TestClient,  # noqa: F811
    sent: list[Email],
) -> None:
    customer("maya@example.com")
    switch_on()
    run_newsletter(SEND)
    token = token_of(newsletters(sent)[0])

    status = app_client.get(f"/api/newsletter/status?t={token}")
    assert status.status_code == 200 and status.json() == {
        "email": "ma•••@example.com",
        "subscribed": True,
    }
    # Gmail's one-click request: a POST from Google's servers, no Origin header, no cookies.
    one_click = app_client.post(
        f"/api/newsletter/unsubscribe?t={token}",
        content="List-Unsubscribe=One-Click",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert one_click.status_code == 200 and one_click.json()["subscribed"] is False
    # Resubscribing only works from our own page.
    assert app_client.post(f"/api/newsletter/subscribe?t={token}").status_code == 403
    again = post(app_client, f"/api/newsletter/subscribe?t={token}")
    assert again.status_code == 200 and again.json()["subscribed"] is True
    assert app_client.get("/api/newsletter/status?t=" + "x" * 43).status_code == 404
    assert app_client.post("/api/newsletter/unsubscribe?t=").status_code == 404


def test_people_switch_it_off_and_on_in_settings(app_client: TestClient) -> None:  # noqa: F811
    ws_id, user_id = customer("maya@example.com")
    assert app_client.get("/api/account/newsletter").status_code == 401
    sign_in(app_client, ws_id, user_id)
    assert app_client.get("/api/account/newsletter").json()["subscribed"] is True
    r = app_client.put(
        "/api/account/newsletter", json={"subscribed": False}, headers={"Origin": ORIGIN}
    )
    assert r.status_code == 200 and r.json()["subscribed"] is False
    with system_session() as db:
        user = db.get(User, user_id)
        assert user is not None and user.newsletter is False and user.newsletter_changed_at


def test_it_switches_itself_on_when_the_first_customer_signs_up(sent: list[Email]) -> None:
    customer("early@example.com")  # signed up before the owner asked: doesn't count
    with system_session() as db:
        db.add(
            User(
                email="founder@gmail.com",
                workspace_id=DEFAULT_WORKSPACE_ID,
                role="owner",
                is_admin=True,
            )
        )
        newsletter.state(db).auto_after = datetime.now(UTC)
        db.commit()
    # Caegis's own test accounts and pilots don't count either.
    customer("owner+trial@caegis.club")
    customer("Fo.under+test@googlemail.com")
    customer("pilot@example.com", plan="pilot")
    sunday = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    assert run_newsletter(sunday) == 0 and sent == []
    with system_session() as db:
        assert newsletter.state(db).enabled is False

    customer("maya@example.com")
    assert run_newsletter(sunday + timedelta(minutes=15)) == 0  # on, but nothing due yet
    with system_session() as db:
        switch = newsletter.state(db)
        assert switch.enabled is True and switch.auto_after is None
        assert switch.changed_by == newsletter.AUTO_BY
    [report] = sent
    assert report.to == "owner@caegis.club" and report.subject.endswith("newsletter switched on")
    assert "maya@example.com" in report.text
    assert "Monday 14 December 2026, 09:00 (Asia/Kolkata)" in report.text
    # Last Monday's issue, already past, is never sent late to the new customer.
    assert issue(MONDAY - timedelta(days=7)).status == "skipped"

    assert run_newsletter(SEND + timedelta(minutes=10)) > 0
    assert "maya@example.com" in {m.to for m in newsletters(sent)}
    customer("second@example.com")
    run_newsletter(SEND + timedelta(minutes=30))
    assert [m for m in sent if m.subject.endswith("newsletter switched on")] == [report]


# ------------------------------------------------------------------------------- admin


def _admin(client: TestClient) -> None:
    with system_session() as db:
        admin = User(
            email="owner@caegis.club",
            name="Owner",
            workspace_id=DEFAULT_WORKSPACE_ID,
            role="owner",
            is_admin=True,
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id
    sign_in(client, DEFAULT_WORKSPACE_ID, admin_id)


def test_admin_switches_it_on_writes_a_note_previews_and_tests(
    app_client: TestClient,  # noqa: F811
    sent: list[Email],
) -> None:
    ws_id, user_id = customer("maya@example.com")
    sign_in(app_client, ws_id, user_id)
    assert app_client.get("/api/admin/newsletter").status_code == 403
    _admin(app_client)

    page = app_client.get("/api/admin/newsletter").json()
    assert page["enabled"] is False and page["subscribed"] == 2  # Maya and the owner
    assert page["schedule"] == {"weekday": "Monday", "hour": 9, "timezone": "Asia/Kolkata"}
    assert page["upcoming"]["preview_html"]

    r = app_client.put(
        "/api/admin/newsletter/upcoming",
        json={"subject": "Big week", "note": "A word from the founder."},
        headers={"Origin": ORIGIN},
    )
    assert r.status_code == 200 and r.json()["subject"] == "Big week"
    page = app_client.get("/api/admin/newsletter").json()
    assert page["upcoming"]["note"] == "A word from the founder."
    assert "A word from the founder." in page["upcoming"]["preview_html"]

    test = post(app_client, "/api/admin/newsletter/test")
    assert test.status_code == 200 and test.json()["sent_to"] == "owner@caegis.club"
    assert [m.subject for m in sent] == ["[Test] Big week"]
    assert token_of(sent[0]) != "preview"

    arm = app_client.put(
        "/api/admin/newsletter", json={"enabled": False, "auto": True}, headers={"Origin": ORIGIN}
    )
    assert arm.json()["enabled"] is False and arm.json()["auto_after"]
    assert app_client.get("/api/admin/newsletter").json()["auto_after"] == arm.json()["auto_after"]
    disarm = app_client.put(
        "/api/admin/newsletter", json={"enabled": False, "auto": False}, headers={"Origin": ORIGIN}
    )
    assert disarm.json()["auto_after"] is None
    app_client.put(
        "/api/admin/newsletter", json={"enabled": False, "auto": True}, headers={"Origin": ORIGIN}
    )

    on = app_client.put("/api/admin/newsletter", json={"enabled": True}, headers={"Origin": ORIGIN})
    assert on.status_code == 200 and on.json() == {"enabled": True, "auto_after": None}
    skip = app_client.put(
        "/api/admin/newsletter/upcoming", json={"skip": True}, headers={"Origin": ORIGIN}
    )
    assert skip.json()["status"] == "skipped"
