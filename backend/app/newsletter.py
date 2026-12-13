"""The weekly newsletter: the week's caegis.club articles, sent to everyone with an account.

Everyone who signs up gets it until they unsubscribe: from the link in every issue (which also
works as one-click unsubscribe in Gmail and Apple Mail, RFC 8058) or in Settings. Nothing is sent
until an administrator switches the newsletter on in the admin page, or until the first customer
signs up after the administrator asked for that (``NewsletterState.auto_after``).

Each week has one issue (``NewsletterIssue.week`` is its send date in ``newsletter_timezone``).
It collects the articles published on the website in the seven days up to its send date, read from
the site's feed (``/blog/feed.json``). Readers get the articles for their markets (India or
US/UK); someone whose markets had no new article that week is skipped, unless the administrator
wrote a note. An issue starts at its send time, from the maintenance loop, and goes out a batch
per pass. A ``NewsletterDelivery`` row is written before each email is sent, so a restart never
sends anyone the same issue twice. An issue that has not started within a day of its send time
(the newsletter was off, or the server was down) is skipped rather than sent late.
"""

from __future__ import annotations

import html
import logging
import secrets
import time as clock
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import (
    NewsletterDelivery,
    NewsletterIssue,
    NewsletterState,
    User,
    Workspace,
    WorkspaceSettings,
)
from app.notify import Email, owner_emails, send, send_all
from app.tenancy import system_session

log = logging.getLogger(__name__)

KIND = "newsletter"
# An issue that has not started this long after its send time is skipped, not sent late.
START_WINDOW = timedelta(hours=24)
FEED_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
# Article markets in the site's feed: "in" (caegis.club/in/blog) and "global" (/blog: US and UK).
MARKET_OF_AUDIENCE = {"IN": "in", "US": "global", "UK": "global"}
# At most this many articles in one email; the rest are a link to the blog.
MAX_ARTICLES = 8
# NewsletterState.changed_by when the switch turned itself on for the first customer.
AUTO_BY = "automatic: first customer signed up"


def utcnow() -> datetime:
    return datetime.now(UTC)


# ------------------------------------------------------------------------------- schedule


def _zone(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.newsletter_timezone)


def send_time(week: date, settings: Settings | None = None) -> datetime:
    settings = settings or get_settings()
    local = datetime.combine(week, time(settings.newsletter_hour), _zone(settings))
    return local.astimezone(UTC)


def due_week(now: datetime, settings: Settings | None = None) -> date:
    """The latest send date whose send time has passed."""
    settings = settings or get_settings()
    local = now.astimezone(_zone(settings))
    week = local.date() - timedelta(days=(local.weekday() - settings.newsletter_weekday) % 7)
    if send_time(week, settings) > now:
        week -= timedelta(days=7)
    return week


def next_week(now: datetime, settings: Settings | None = None) -> date:
    """The next send date whose send time is still ahead."""
    return due_week(now, settings) + timedelta(days=7)


# ------------------------------------------------------------------------------- articles


@dataclass(frozen=True)
class Article:
    url: str
    title: str
    summary: str
    published: date
    market: str  # in | global
    kicker: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "summary": self.summary,
            "published": self.published.isoformat(),
            "market": self.market,
            "kicker": self.kicker,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Article:
        return cls(
            url=str(d["url"]),
            title=str(d["title"]),
            summary=str(d.get("summary", "")),
            published=date.fromisoformat(str(d["published"])),
            market=str(d.get("market", "global")),
            kicker=str(d.get("kicker", "")),
        )


class FeedUnavailable(Exception):
    pass


def feed_url(settings: Settings) -> str:
    return settings.newsletter_feed_url or f"{settings.site_url.rstrip('/')}/blog/feed.json"


def parse_feed(data: Any, site_url: str) -> list[Article]:
    """Articles from a JSON Feed 1.1 document. Items that are not caegis.club pages are ignored."""
    site = urlsplit(site_url).netloc
    out: list[Article] = []
    items = data.get("items") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        title = html.unescape(str(item.get("title") or "")).strip()
        published = str(item.get("date_published") or "")[:10]
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != site or not title:
            continue
        try:
            day = date.fromisoformat(published)
        except ValueError:
            continue
        raw_extra = item.get("_caegis")
        extra: dict[str, Any] = raw_extra if isinstance(raw_extra, dict) else {}
        market = (
            "in" if (extra.get("market") == "in" or parts.path.startswith("/in/")) else "global"
        )
        out.append(
            Article(
                url=url,
                title=title[:300],
                summary=html.unescape(str(item.get("summary") or "")).strip()[:600],
                published=day,
                market=market,
                kicker=html.unescape(str(extra.get("kicker") or ""))[:80],
            )
        )
    return out


def fetch_articles(settings: Settings | None = None) -> list[Article]:
    settings = settings or get_settings()
    try:
        response = httpx.get(feed_url(settings), timeout=FEED_TIMEOUT, follow_redirects=False)
        response.raise_for_status()
        return parse_feed(response.json(), settings.site_url)
    except (httpx.HTTPError, ValueError) as exc:
        raise FeedUnavailable(f"{type(exc).__name__}: {str(exc)[:200]}") from exc


def week_articles(articles: list[Article], week: date) -> list[Article]:
    """Articles published in the seven days up to and including the send date, newest first."""
    picked = [a for a in articles if week - timedelta(days=7) < a.published <= week]
    return sorted(picked, key=lambda a: (a.published, a.title), reverse=True)


def for_markets(articles: list[Article], audience: list[str] | None) -> list[Article]:
    """A reader's articles: those for their markets (all of them if no market is set)."""
    wanted = {MARKET_OF_AUDIENCE[m] for m in audience or [] if m in MARKET_OF_AUDIENCE}
    return [a for a in articles if not wanted or a.market in wanted]


# ------------------------------------------------------------------------------- the email


def _first_name(name: str) -> str:
    return (name or "").strip().split(" ")[0][:40]


def _tracked(url: str, week: date) -> str:
    query = urlencode(
        {
            "utm_source": "newsletter",
            "utm_medium": "email",
            "utm_campaign": f"weekly-{week.isoformat()}",
        }
    )
    return f"{url}{'&' if '?' in url else '?'}{query}"


def default_subject(articles: list[Article]) -> str:
    if not articles:
        return "Caegis weekly"
    return f"Caegis weekly: {articles[0].title}"[:200]


def unsubscribe_links(token: str, settings: Settings) -> tuple[str, str]:
    """(the page linked in the email, the one-click URL mail apps POST to)."""
    page = f"{settings.frontend_url.rstrip('/')}/newsletter/unsubscribe?{urlencode({'t': token})}"
    api = settings.api_public_url.rstrip("/")
    one_click = f"{api}/api/newsletter/unsubscribe?{urlencode({'t': token})}"
    return page, one_click


def build_email(
    *,
    to: str,
    name: str,
    token: str,
    week: date,
    subject: str,
    note: str,
    articles: list[Article],
    settings: Settings | None = None,
    kind: str = KIND,
) -> Email:
    settings = settings or get_settings()
    e = html.escape
    page, one_click = unsubscribe_links(token, settings)
    app_url = settings.frontend_url.rstrip("/")
    settings_url = f"{app_url}/settings"
    more = len(articles) - MAX_ARTICLES
    articles = articles[:MAX_ARTICLES]
    india = bool(articles) and articles[0].market == "in"
    blog = f"{settings.site_url.rstrip('/')}{'/in/blog' if india else '/blog'}"
    first = _first_name(name)
    hello = f"Hi {first}," if first else "Hi,"
    dated = f"{week.day} {week:%B %Y}"
    note_paras = [p.strip() for p in note.strip().split("\n\n") if p.strip()]

    # ---- plain text
    lines = [hello, ""]
    for p in note_paras:
        lines += [p, ""]
    if articles:
        lines += ["New on the Caegis blog this week:", ""]
        for a in articles:
            lines += (
                [a.title, a.summary, _tracked(a.url, week), ""]
                if a.summary
                else [
                    a.title,
                    _tracked(a.url, week),
                    "",
                ]
            )
    if more > 0:
        lines += [f"{more} more on the blog: {_tracked(blog, week)}", ""]
    lines += [
        f"Check your next video before you post: {app_url}",
        "",
        "—",
        "You're getting the Caegis weekly because you have a Caegis account.",
        f"Unsubscribe: {page}",
        f"Email settings: {settings_url}",
    ]
    if settings.newsletter_postal_address:
        lines.append(settings.newsletter_postal_address)
    text = "\n".join(lines).strip()

    # ---- HTML
    font = "font-family:Inter,Segoe UI,Arial,sans-serif"
    blocks = [
        f'<p style="margin:0 0 4px;font-size:12px;letter-spacing:.08em;text-transform:uppercase;'
        f'color:#6b7590">Caegis weekly · {e(dated)}</p>',
        f'<p style="margin:18px 0 14px">{e(hello)}</p>',
    ]
    blocks += [
        f'<p style="margin:0 0 14px">{e(p).replace(chr(10), "<br>")}</p>' for p in note_paras
    ]
    if articles:
        blocks.append(
            '<p style="margin:22px 0 10px;font-weight:600;color:#1b2233">'
            "New on the Caegis blog this week</p>"
        )
        for a in articles:
            href = e(_tracked(a.url, week), quote=True)
            kicker = (
                f'<div style="font-size:12px;color:#6b7590;margin-bottom:4px">{e(a.kicker)}</div>'
                if a.kicker
                else ""
            )
            summary = (
                f'<div style="margin-top:6px;color:#3a4357">{e(a.summary)}</div>'
                if a.summary
                else ""
            )
            blocks.append(
                '<div style="border:1px solid #e3e7f0;border-radius:10px;padding:14px 16px;'
                f'margin:0 0 12px">{kicker}'
                f'<a href="{href}" style="color:#1b2233;font-weight:600;font-size:16px;'
                f'text-decoration:none">{e(a.title)}</a>{summary}'
                f'<div style="margin-top:8px"><a href="{href}" style="color:#3b6cf0;'
                'text-decoration:none;font-weight:600">Read the article →</a></div></div>'
            )
    if more > 0:
        blocks.append(
            f'<p style="margin:4px 0 0"><a href="{e(_tracked(blog, week), quote=True)}" '
            'style="color:#3b6cf0;font-weight:600;text-decoration:none">'
            f"{more} more on the blog →</a></p>"
        )
    blocks.append(
        f'<p style="margin:22px 0"><a href="{e(app_url, quote=True)}" style="background:#4f7cff;'
        "color:#fff;text-decoration:none;padding:12px 20px;border-radius:8px;font-weight:600;"
        'display:inline-block">Check your next video</a></p>'
    )
    address = (
        f"<br>{e(settings.newsletter_postal_address)}" if settings.newsletter_postal_address else ""
    )
    blocks.append(
        '<p style="margin:28px 0 0;padding-top:14px;border-top:1px solid #e3e7f0;color:#6b7590;'
        'font-size:12px;line-height:1.6">'
        "You're getting the Caegis weekly because you have a Caegis account.<br>"
        f'<a href="{e(page, quote=True)}" style="color:#6b7590">Unsubscribe</a> · '
        f'<a href="{e(settings_url, quote=True)}" style="color:#6b7590">Email settings</a>'
        f"<br>Caegis · caegis.club{address}</p>"
    )
    body = (
        f'<div style="{font};font-size:15px;line-height:1.55;color:#1b2233;max-width:560px">'
        f"{''.join(blocks)}</div>"
    )
    return Email(
        to=to,
        subject=subject,
        text=text,
        kind=kind,
        html=body,
        headers=(
            ("List-Unsubscribe", f"<{one_click}>"),
            ("List-Unsubscribe-Post", "List-Unsubscribe=One-Click"),
        ),
    )


# ------------------------------------------------------------------------------- subscribers


def ensure_token(user: User) -> str:
    if not user.newsletter_token:
        user.newsletter_token = secrets.token_urlsafe(32)
    return user.newsletter_token


def set_subscribed(db: Session, user: User, subscribed: bool, at: datetime | None = None) -> None:
    if user.newsletter != subscribed:
        user.newsletter = subscribed
        user.newsletter_changed_at = at or utcnow()


def user_by_token(db: Session, token: str) -> User | None:
    token = (token or "").strip()
    if not 20 <= len(token) <= 64:
        return None
    return db.scalar(select(User).where(User.newsletter_token == token))


def _eligible():  # type: ignore[no-untyped-def]
    """People the newsletter goes to: active, subscribed, in an account that is not suspended."""
    return (
        select(User)
        .join(Workspace, Workspace.id == User.workspace_id)
        .where(User.active.is_(True), User.newsletter.is_(True), Workspace.status != "suspended")
    )


def subscriber_counts(db: Session) -> dict[str, int]:
    subscribed = db.scalar(select(func.count()).select_from(_eligible().subquery())) or 0
    unsubscribed = (
        db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.active.is_(True), User.newsletter.is_(False))
        )
        or 0
    )
    return {"subscribed": subscribed, "unsubscribed": unsubscribed}


def _markets(db: Session, workspace_id: uuid.UUID) -> list[str]:
    ws_settings = db.get(WorkspaceSettings, workspace_id)
    return list(ws_settings.default_markets or []) if ws_settings else []


# ------------------------------------------------------------------------------- issues


def state(db: Session) -> NewsletterState:
    row = db.get(NewsletterState, 1)
    if row is None:
        row = NewsletterState(id=1, enabled=False, changed_by="")
        db.add(row)
        db.flush()
    return row


def issue_for(db: Session, week: date) -> NewsletterIssue:
    issue = db.scalar(select(NewsletterIssue).where(NewsletterIssue.week == week))
    if issue is None:
        issue = NewsletterIssue(week=week, status="draft", subject="", note="", posts=[], detail="")
        db.add(issue)
        db.flush()
    return issue


def issue_articles(issue: NewsletterIssue) -> list[Article]:
    return [Article.from_dict(p) for p in issue.posts or []]


def _start(db: Session, issue: NewsletterIssue, now: datetime, settings: Settings) -> bool:
    """Fix the issue's articles and start sending. False if it cannot start on this pass."""
    if now > send_time(issue.week, settings) + START_WINDOW:
        issue.status = "skipped"
        issue.detail = "Not started within a day of its send time."
        return False
    try:
        articles = week_articles(fetch_articles(settings), issue.week)
    except FeedUnavailable as exc:
        issue.detail = f"The website's article feed did not load ({exc}); retrying."[:300]
        log.warning("newsletter: feed unavailable: %s", exc)
        return False
    if not articles and not issue.note.strip():
        issue.status = "skipped"
        issue.detail = "No new articles this week."
        issue.finished_at = now
        return False
    issue.posts = [a.as_dict() for a in articles]
    issue.subject = issue.subject.strip() or default_subject(articles)
    issue.status = "sending"
    issue.started_at = now
    issue.detail = ""
    return True


def _send_batch(issue_id: uuid.UUID, settings: Settings) -> tuple[int, bool]:
    """Send up to ``newsletter_batch`` copies. Returns (attempted, finished)."""
    with system_session() as db:
        issue = db.get(NewsletterIssue, issue_id)
        assert issue is not None
        done = select(NewsletterDelivery.user_id).where(NewsletterDelivery.issue_id == issue_id)
        users = db.scalars(
            _eligible()
            .where(User.id.not_in(done))
            .order_by(User.created_at)
            .limit(settings.newsletter_batch)
        ).all()
        week, subject, note = issue.week, issue.subject, issue.note
        articles = issue_articles(issue)
        targets = []
        for user in users:
            targets.append(
                (
                    user.id,
                    user.email,
                    user.name,
                    ensure_token(user),
                    _markets(db, user.workspace_id),
                )
            )
        db.commit()
    attempted = 0
    for user_id, email, name, token, markets in targets:
        mine = for_markets(articles, markets)
        status = "no_articles"
        with system_session() as db:
            if not mine and not note.strip():
                db.add(NewsletterDelivery(issue_id=issue_id, user_id=user_id, status=status))
                db.commit()
                continue
            # Recorded before sending: a crash mid-send costs this person one issue rather than
            # sending it to them twice.
            db.add(NewsletterDelivery(issue_id=issue_id, user_id=user_id, status="sending"))
            db.commit()
        message = build_email(
            to=email,
            name=name,
            token=token,
            week=week,
            subject=subject,
            note=note,
            articles=mine,
            settings=settings,
        )
        ok = send(message, settings)
        attempted += 1
        with system_session() as db:
            row = db.get(NewsletterDelivery, (issue_id, user_id))
            if row is not None:
                row.status = "sent" if ok else "failed"
            issue = db.get(NewsletterIssue, issue_id)
            assert issue is not None
            if ok:
                issue.sent_count += 1
            else:
                issue.failed_count += 1
            db.commit()
        if settings.newsletter_send_interval_seconds > 0:
            clock.sleep(settings.newsletter_send_interval_seconds)
    return attempted, len(targets) < settings.newsletter_batch


def _base_address(email: str) -> str:
    """The mailbox an address delivers to: no +tag, and no dots for Gmail."""
    local, _, domain = email.strip().lower().partition("@")
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local, domain = local.replace(".", ""), "gmail.com"
    return f"{local}@{domain}"


def first_customer(db: Session, since: datetime, settings: Settings) -> User | None:
    """The first customer account created after ``since``.

    A customer is the owner of a new account who is not one of Caegis's own people: not an
    administrator, not an owner-notification address, and not a +tag or Gmail-dot variant of
    either (the usual way to make a test account). Pilot accounts don't count.
    """
    internal = {_base_address(e) for e in settings.owner_notify_emails if e.strip()}
    internal |= {
        _base_address(e) for e in db.scalars(select(User.email).where(User.is_admin.is_(True)))
    }
    candidates = db.scalars(
        select(User)
        .join(Workspace, Workspace.id == User.workspace_id)
        .where(
            User.created_at > since,
            User.role == "owner",
            User.is_admin.is_(False),
            User.active.is_(True),
            Workspace.plan != "pilot",
        )
        .order_by(User.created_at)
    ).all()
    return next((u for u in candidates if _base_address(u.email) not in internal), None)


def auto_switch_on(db: Session, now: datetime, settings: Settings) -> User | None:
    """Switch the newsletter on if it is waiting for the first customer and one has signed up.

    Returns that customer when the switch turned on on this call.
    """
    switch = state(db)
    if switch.enabled or switch.auto_after is None:
        return None
    customer = first_customer(db, switch.auto_after, settings)
    if customer is None:
        return None
    switch.enabled = True
    switch.changed_at = now
    switch.changed_by = AUTO_BY
    switch.auto_after = None
    # The first issue is the next one ahead: one whose send time has already passed is not sent
    # late to someone who signed up minutes ago.
    missed = issue_for(db, due_week(now, settings))
    if missed.status == "draft":
        missed.status = "skipped"
        missed.detail = "The newsletter was off at its send time."
        missed.finished_at = now
    log.info("newsletter: switched on for the first customer")
    return customer


def _local(at: datetime, settings: Settings) -> str:
    local = at.astimezone(_zone(settings))
    return f"{local:%A %d %B %Y, %H:%M} ({settings.newsletter_timezone})"


def run_newsletter(now: datetime | None = None, settings: Settings | None = None) -> int:
    """From the maintenance loop: start this week's issue when it is due and send a batch.

    Returns the number of newsletters sent or attempted on this pass.
    """
    settings = settings or get_settings()
    now = now or utcnow()
    with system_session() as db:
        customer = auto_switch_on(db, now, settings)
        report = None
        if customer is not None:
            first_issue = send_time(next_week(now, settings), settings)
            report = (
                f"{customer.email} signed up on {_local(customer.created_at, settings)}: the first "
                f"customer since you asked for the newsletter to start then. The weekly newsletter "
                f"is now on. The first issue goes out {_local(first_issue, settings)}, to everyone "
                f"subscribed. You can preview it, edit it or switch the newsletter off again in "
                f"Admin, under Newsletter."
            )
        enabled = state(db).enabled
        db.commit()
    if report:
        send_all(
            owner_emails("Weekly newsletter switched on", report, "newsletter_report", settings)
        )
    if not enabled:
        return 0
    with system_session() as db:
        issue = issue_for(db, due_week(now, settings))
        if issue.status == "draft":
            _start(db, issue, now, settings)
        db.commit()
        if issue.status != "sending":
            return 0
        issue_id = issue.id
    attempted, finished = _send_batch(issue_id, settings)
    if finished:
        with system_session() as db:
            done = db.get(NewsletterIssue, issue_id)
            assert done is not None
            done.status = "sent"
            done.finished_at = utcnow()
            summary = (
                f"The Caegis weekly for {done.week.isoformat()} went to {done.sent_count} "
                f"people ({done.failed_count} failed). Subject: {done.subject}"
            )
            db.commit()
        send_all(owner_emails("Weekly newsletter sent", summary, "newsletter_report", settings))
    return attempted


# ------------------------------------------------------------------------------- admin


def upcoming_week(db: Session, now: datetime, settings: Settings) -> date:
    """The issue the admin page edits: one being sent now, else the next one due."""
    current = db.scalar(
        select(NewsletterIssue).where(
            NewsletterIssue.week == due_week(now, settings), NewsletterIssue.status == "sending"
        )
    )
    return current.week if current else next_week(now, settings)


def preview(
    db: Session, week: date, to: str, name: str, token: str, settings: Settings
) -> tuple[Email, list[Article], str]:
    """The email the issue for ``week`` would be if it went out now (articles so far)."""
    issue = issue_for(db, week)
    if issue.status in {"sending", "sent"}:
        articles, detail = issue_articles(issue), ""
    else:
        try:
            articles, detail = week_articles(fetch_articles(settings), week), ""
        except FeedUnavailable as exc:
            articles, detail = [], f"The website's article feed did not load ({exc})."
    message = build_email(
        to=to,
        name=name,
        token=token,
        week=week,
        subject=issue.subject.strip() or default_subject(articles),
        note=issue.note,
        articles=articles,
        settings=settings,
        kind="newsletter_test",
    )
    return message, articles, detail
