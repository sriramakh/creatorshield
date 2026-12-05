"""Plan usage: reviews per monthly cycle, the plan limit, and the 80% / 100% alerts.

A review is counted when it is created (an upload or an import). Re-running a review and attaching
the
creator's own file to an imported one are part of the same review and are not counted again; the
instant
caption check is free. Counts live in ``usage_events`` so they survive the 72-hour review retention.
"""

from __future__ import annotations

import math
import uuid
from calendar import monthrange
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.accounts import TRIAL_PLAN, workspace_open
from app.config import get_settings
from app.models import UsageEvent, User, Workspace
from app.notify import Email, owner_emails

ALERT_LEVELS = (80, 100)


def _add_months(moment: datetime, months: int) -> datetime:
    year = moment.year + (moment.month - 1 + months) // 12
    month = (moment.month - 1 + months) % 12 + 1
    day = min(moment.day, monthrange(year, month)[1])
    return moment.replace(year=year, month=month, day=day)


def cycle_window(anchor: datetime | None, at: datetime | None = None) -> tuple[datetime, datetime]:
    """The monthly usage cycle containing ``at``.

    Months are counted from ``anchor`` (the first payment),
    or the calendar month when there is no anchor."""
    at = at or datetime.now(UTC)
    if anchor is None:
        start = at.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        return start, _add_months(start, 1)
    anchor = anchor.astimezone(UTC)
    if at < anchor:
        return anchor, _add_months(anchor, 1)
    months = (at.year - anchor.year) * 12 + (at.month - anchor.month)
    start = _add_months(anchor, months)
    if start > at:
        months -= 1
        start = _add_months(anchor, months)
    return start, _add_months(anchor, months + 1)


# A free trial's reviews count over the whole life of the account, not per month.
TRIAL_WINDOW_END = datetime(9999, 1, 1, tzinfo=UTC)


def usage_window(ws: Workspace, at: datetime | None = None) -> tuple[datetime, datetime]:
    """The period whose reviews count against the limit: the monthly cycle, or the whole trial."""
    if ws.plan == TRIAL_PLAN:
        return ws.created_at, TRIAL_WINDOW_END
    return cycle_window(ws.cycle_anchor, at)


def used_in_cycle(
    db: Session, ws: Workspace, start: datetime, end: datetime, kind: str = "review"
) -> int:
    """Counted events of one kind (reviews, or chat questions) in the window."""
    return int(
        db.scalar(
            select(func.count())
            .select_from(UsageEvent)
            .where(
                UsageEvent.workspace_id == ws.id,
                UsageEvent.kind == kind,
                UsageEvent.created_at >= start,
                UsageEvent.created_at < end,
            )
        )
        or 0
    )


def usage_summary(db: Session, ws: Workspace, at: datetime | None = None) -> dict[str, object]:
    at = at or datetime.now(UTC)
    start, end = usage_window(ws, at)
    return {
        "used": used_in_cycle(db, ws, start, end),
        "limit": ws.review_limit,
        "trial": ws.plan == TRIAL_PLAN,
        "cycle_start": start.isoformat(),
        "cycle_end": end.isoformat(),
        "open": workspace_open(ws, at),
    }


def closed_message(ws: Workspace) -> str:
    if ws.status == "suspended":
        return "This account is suspended. Email hello@caegis.club for help."
    return (
        "Your Caegis plan has ended, so new reviews are paused. Renew at "
        f"{get_settings().pricing_url} to continue. Your existing reviews stay available."
    )


def _date(moment: datetime) -> str:
    return f"{moment.day} {moment:%B %Y}"


def _workspace_for_update(db: Session) -> Workspace:
    ws_id = db.info.get("workspace_id")
    if ws_id is None:
        raise HTTPException(401, "Sign in to continue.")
    ws = db.get(Workspace, uuid.UUID(str(ws_id)), with_for_update=True)
    if ws is None:
        raise HTTPException(401, "Sign in to continue.")
    return ws


def precheck_review(db: Session) -> None:
    """Fail fast (before an upload is stored) when the plan cannot take another review."""
    ws_id = db.info.get("workspace_id")
    ws = db.get(Workspace, uuid.UUID(str(ws_id))) if ws_id else None
    if ws is None:
        raise HTTPException(401, "Sign in to continue.")
    at = datetime.now(UTC)
    if not workspace_open(ws, at):
        raise HTTPException(402, closed_message(ws))
    if ws.review_limit is not None:
        start, end = usage_window(ws, at)
        if used_in_cycle(db, ws, start, end) >= ws.review_limit:
            raise HTTPException(402, limit_message(ws, end))
    db.commit()  # end the read transaction; the counted check happens in reserve_review


def limit_message(ws: Workspace, cycle_end: datetime) -> str:
    limit = ws.review_limit or 0
    if ws.plan == TRIAL_PLAN:
        return (
            f"You've used your {limit} free reviews. Subscribe at {get_settings().pricing_url} "
            "with the email you signed up with and your account upgrades straight away."
        )
    return (
        f"You've used all {limit} reviews in this billing cycle. It resets on {_date(cycle_end)}. "
        "To add reviews now, email hello@caegis.club."
    )


def reserve_review(db: Session, analysis_id: uuid.UUID) -> list[Email]:
    """Count one review in the caller's transaction (commit it together with the review).

    Locks the workspace row, so concurrent uploads cannot both take the last review. Raises 402 when
    the plan is closed or the cycle's limit is reached. Returns alert emails to send after commit.
    """
    ws = _workspace_for_update(db)
    at = datetime.now(UTC)
    if not workspace_open(ws, at):
        raise HTTPException(402, closed_message(ws))
    start, end = usage_window(ws, at)
    used = used_in_cycle(db, ws, start, end)
    if ws.review_limit is not None and used >= ws.review_limit:
        raise HTTPException(402, limit_message(ws, end))
    db.add(UsageEvent(workspace_id=ws.id, analysis_id=analysis_id, kind="review"))
    if ws.review_limit is None:
        return []
    used += 1
    emails: list[Email] = []
    sent = [a for a in (ws.usage_alerts or []) if a.startswith(start.isoformat())]
    for level in ALERT_LEVELS:
        key = f"{start.isoformat()}:{level}"
        if ws.plan == TRIAL_PLAN and level < 100:
            continue  # a trial is a handful of reviews: only "used up" is worth an email
        if used >= math.ceil(ws.review_limit * level / 100) and key not in sent:
            sent.append(key)
            emails += _alert_emails(db, ws, level, used, end)
    ws.usage_alerts = sent
    return emails


def _alert_emails(db: Session, ws: Workspace, level: int, used: int, end: datetime) -> list[Email]:
    limit = ws.review_limit or 0
    settings = get_settings()
    users = db.scalars(select(User).where(User.workspace_id == ws.id, User.active.is_(True))).all()
    if ws.plan == TRIAL_PLAN:
        who = ", ".join(u.email for u in users) or ws.name
        return [
            Email(
                to=u.email,
                subject="You've used your free Caegis reviews",
                text=(
                    f"You've used the {limit} free video reviews in your Caegis trial.\n\n"
                    f"To keep reviewing, subscribe with {u.email}. Your account upgrades as soon "
                    "as the payment goes through, and you keep signing in the same way.\n\n"
                    "Questions? Just reply to this email."
                ),
                kind="trial_used",
                action_url=settings.pricing_url,
                action_label="See plans",
            )
            for u in users
        ] + owner_emails(
            f"Trial used up: {who}",
            f"{who} has used all {limit} free trial reviews.\nWorkspace: {ws.id}",
            "owner_trial_used",
        )
    if level >= 100:
        subject = "You've used all your Caegis reviews for this cycle"
        body = (
            f"You've used all {limit} video reviews in your current billing cycle. New reviews are "
            f"paused until {_date(end)}, when your allowance resets.\n\n"
            "Need more before then? Reply to this email and we'll sort it out. The instant caption "
            "check keeps working."
        )
    else:
        subject = f"You've used {used} of your {limit} Caegis reviews"
        body = (
            f"You've used {used} of the {limit} video reviews in your current billing cycle "
            f"({level}%). Your allowance resets on {_date(end)}.\n\n"
            "If you expect to need more, reply to this email."
        )
    emails = [
        Email(
            to=u.email,
            subject=subject,
            text=body,
            kind=f"usage_{level}",
            action_url=settings.frontend_url.rstrip("/") + "/dashboard",
            action_label="Open Caegis",
        )
        for u in users
    ]
    who = ", ".join(u.email for u in users) or ws.name
    emails += owner_emails(
        f"Usage {level}%: {who}",
        f"{who} has used {used} of {limit} reviews in the cycle ending {_date(end)}.\n"
        f"Workspace: {ws.id} ({ws.plan})",
        f"owner_usage_{level}",
    )
    return emails
