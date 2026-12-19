"""Usage and costs for the owner: what each account did, what it cost and the storage it holds.

GET /api/admin/usage (administrators only) is polled by the admin "Usage and costs" page. It returns
counts, times, verdicts, costs and file sizes, never content: no captions, transcripts, findings or
chat messages.

- Reviews and questions come from ``usage_events`` and costs from ``ai_usage`` and ``paid_lookups``,
  so they outlast the reviews, which are deleted after the retention period.
- Storage is measured on disk, because large uploads are replaced by a smaller working copy.
"""

from __future__ import annotations

import os
import shutil
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.billing import require_admin
from app.billing.razorpay import PLAN_LABELS
from app.billing.usage import usage_summary
from app.config import get_settings
from app.models import (
    AiUsage,
    Analysis,
    AnalysisStat,
    AuthSession,
    PaidLookup,
    UsageEvent,
    User,
    Workspace,
)
from app.tenancy import system_session

router = APIRouter(prefix="/api/admin", tags=["admin"])

ACTIVITY_LIMIT = 100


@dataclass
class _Tally:
    reviews: int = 0
    questions: int = 0
    review_cost: float = 0.0
    question_cost: float = 0.0
    lookup_cost: float = 0.0
    storage_bytes: int = 0
    videos: int = 0
    reviewed: set[uuid.UUID | None] = field(default_factory=set)  # reviews with a known cost

    @property
    def cost(self) -> float:
        return self.review_cost + self.question_cost + self.lookup_cost

    def out(self) -> dict[str, Any]:
        n = len(self.reviewed)
        return {
            "reviews": self.reviews,
            "questions": self.questions,
            "review_cost_usd": round(self.review_cost, 6),
            "question_cost_usd": round(self.question_cost, 6),
            "lookup_cost_usd": round(self.lookup_cost, 6),
            "cost_usd": round(self.cost, 6),
            "cost_per_review_usd": round(self.review_cost / n, 6) if n else None,
            "storage_bytes": self.storage_bytes,
            "videos": self.videos,
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _dir_bytes(path: str) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                continue  # deleted while we were looking
    return total


def stored_bytes(storage_dir: Path) -> dict[str, int]:
    """Bytes on disk for each review folder (video, working copy and sampled frames)."""
    try:
        with os.scandir(storage_dir / "analyses") as entries:
            return {e.name: _dir_bytes(e.path) for e in entries if e.is_dir(follow_symlinks=False)}
    except OSError:
        return {}


def _disk(storage_dir: Path) -> dict[str, int] | None:
    try:
        usage = shutil.disk_usage(storage_dir)
    except OSError:
        return None
    return {"used_bytes": usage.used, "total_bytes": usage.used + usage.free}


def _activity(
    db: Session, since: datetime, account: uuid.UUID | None, who: dict[uuid.UUID, str]
) -> list[dict[str, Any]]:
    """Newest first: sign-ups, reviews, and questions (one line per review asked about)."""
    signups = select(User.workspace_id, User.created_at).where(User.created_at >= since)
    reviews = select(UsageEvent.workspace_id, UsageEvent.analysis_id, UsageEvent.created_at).where(
        UsageEvent.kind == "review", UsageEvent.created_at >= since
    )
    asked = (
        select(
            UsageEvent.workspace_id,
            UsageEvent.analysis_id,
            func.max(UsageEvent.created_at).label("at"),
            func.count().label("n"),
        )
        .where(UsageEvent.kind == "chat", UsageEvent.created_at >= since)
        .group_by(UsageEvent.workspace_id, UsageEvent.analysis_id)
    )
    if account:
        signups = signups.where(User.workspace_id == account)
        reviews = reviews.where(UsageEvent.workspace_id == account)
        asked = asked.where(UsageEvent.workspace_id == account)

    rows: list[dict[str, Any]] = []
    for ws_id, at in db.execute(signups.order_by(User.created_at.desc()).limit(ACTIVITY_LIMIT)):
        rows.append({"type": "signup", "ws": ws_id, "analysis": None, "at": at, "count": 1})
    for ws_id, aid, at in db.execute(
        reviews.order_by(UsageEvent.created_at.desc()).limit(ACTIVITY_LIMIT)
    ):
        rows.append({"type": "review", "ws": ws_id, "analysis": aid, "at": at, "count": 1})
    for ws_id, aid, at, n in db.execute(
        asked.order_by(func.max(UsageEvent.created_at).desc()).limit(ACTIVITY_LIMIT)
    ):
        rows.append({"type": "questions", "ws": ws_id, "analysis": aid, "at": at, "count": n})
    rows = sorted(rows, key=lambda r: r["at"], reverse=True)[:ACTIVITY_LIMIT]

    ids = {r["analysis"] for r in rows if r["analysis"]}
    live = {
        a.id: a
        for a in db.execute(
            select(
                Analysis.id,
                Analysis.platform,
                Analysis.status,
                Analysis.stage,
                Analysis.readiness_verdict,
                Analysis.duration_seconds,
            ).where(Analysis.id.in_(ids))
        )
    }
    kept = {
        s.analysis_id: s
        for s in db.execute(
            select(AnalysisStat.analysis_id, AnalysisStat.platform, AnalysisStat.verdict).where(
                AnalysisStat.analysis_id.in_(ids)
            )
        )
    }
    costs: dict[tuple[uuid.UUID | None, str], float] = {
        (aid, kind): cost or 0.0
        for aid, kind, cost in db.execute(
            select(AiUsage.analysis_id, AiUsage.kind, func.sum(AiUsage.cost_usd))
            .where(AiUsage.analysis_id.in_(ids), AiUsage.cost_usd.is_not(None))
            .group_by(AiUsage.analysis_id, AiUsage.kind)
        )
    }
    out = []
    for r in rows:
        a, stat = live.get(r["analysis"]), kept.get(r["analysis"])
        kind = {"review": "review", "questions": "chat"}.get(r["type"], "")
        out.append(
            {
                "type": r["type"],
                "account_id": str(r["ws"]),
                "who": who.get(r["ws"], ""),
                "at": _iso(r["at"]),
                "count": r["count"],
                "platform": a.platform if a else stat.platform if stat else None,
                # The review itself is deleted after the retention period; its outcome is kept.
                "status": a.status if a else "completed" if stat else None,
                "stage": a.stage if a else None,
                "verdict": a.readiness_verdict if a else stat.verdict if stat else None,
                "duration_seconds": a.duration_seconds if a else None,
                "cost_usd": costs.get((r["analysis"], kind)),
            }
        )
    return out


@router.get("/usage")
def admin_usage(
    request: Request,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
    tz_offset: Annotated[int, Query(ge=-840, le=840)] = 0,
    account: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Everything the page shows for the last ``days`` days, today included.

    ``tz_offset`` is the viewer's offset from UTC in minutes, so a "day" is their day. ``account``
    limits the activity list to one account.
    """
    require_admin(request)
    settings = get_settings()
    zone = timezone(timedelta(minutes=tz_offset))
    now = datetime.now(UTC)
    today = now.astimezone(zone).date()
    first = today - timedelta(days=days - 1)
    since = datetime.combine(first, time.min, tzinfo=zone)

    by_account: dict[uuid.UUID, _Tally] = defaultdict(_Tally)
    by_day = {first + timedelta(days=i): _Tally() for i in range(days)}
    signups_by_day = dict.fromkeys(by_day, 0)
    total = _Tally()
    unpriced = 0

    def tallies(ws_id: uuid.UUID, at: datetime) -> list[_Tally]:
        day = by_day.get(at.astimezone(zone).date())
        return [by_account[ws_id], total, *([day] if day else [])]

    with system_session() as db:
        for ws_id, kind, at in db.execute(
            select(UsageEvent.workspace_id, UsageEvent.kind, UsageEvent.created_at).where(
                UsageEvent.created_at >= since
            )
        ):
            for t in tallies(ws_id, at):
                if kind == "chat":
                    t.questions += 1
                else:
                    t.reviews += 1
        for ws_id, kind, aid, cost, at in db.execute(
            select(
                AiUsage.workspace_id,
                AiUsage.kind,
                AiUsage.analysis_id,
                AiUsage.cost_usd,
                AiUsage.created_at,
            ).where(AiUsage.created_at >= since)
        ):
            if cost is None:  # a model missing from the price table (app/ai_costs.py)
                unpriced += 1
                continue
            for t in tallies(ws_id, at):
                if kind == "chat":
                    t.question_cost += cost
                else:
                    t.review_cost += cost
                    t.reviewed.add(aid)
        for ws_id, cost, at in db.execute(
            select(PaidLookup.workspace_id, PaidLookup.est_cost_usd, PaidLookup.created_at).where(
                PaidLookup.created_at >= since
            )
        ):
            for t in tallies(ws_id, at):
                t.lookup_cost += cost

        sizes = stored_bytes(settings.storage_dir)
        next_delete: dict[uuid.UUID, datetime] = {}
        for aid, ws_id, expires in db.execute(
            select(Analysis.id, Analysis.workspace_id, Analysis.expires_at)
        ):
            size = sizes.get(str(aid), 0)
            if not size:
                continue
            by_account[ws_id].storage_bytes += size
            by_account[ws_id].videos += 1
            next_delete[ws_id] = min(expires, next_delete.get(ws_id, expires))
        total.storage_bytes = sum(sizes.values())
        total.videos = sum(1 for size in sizes.values() if size)

        users: dict[uuid.UUID, list[User]] = defaultdict(list)
        for u in db.scalars(select(User).order_by(User.created_at)):
            users[u.workspace_id].append(u)
        seen: dict[uuid.UUID, datetime] = {
            ws_id: at
            for ws_id, at in db.execute(
                select(AuthSession.workspace_id, func.max(AuthSession.last_seen_at)).group_by(
                    AuthSession.workspace_id
                )
            )
        }
        who: dict[uuid.UUID, str] = {}
        accounts = []
        for ws in db.scalars(select(Workspace).order_by(Workspace.created_at.desc())):
            people = users[ws.id]
            who[ws.id] = ", ".join(u.email for u in people) or ws.name
            created = ws.created_at.astimezone(zone).date()
            if created in signups_by_day:
                signups_by_day[created] += 1
            # Signing out deletes the session, so fall back to the last sign-in.
            moments = [u.last_login_at for u in people if u.last_login_at]
            if ws.id in seen:
                moments.append(seen[ws.id])
            accounts.append(
                {
                    "id": str(ws.id),
                    "who": who[ws.id],
                    "name": ws.name,
                    "plan": ws.plan,
                    "plan_label": PLAN_LABELS.get(ws.plan, ws.plan),
                    "status": ws.status,
                    "created_at": _iso(ws.created_at),
                    "last_seen_at": _iso(max(moments, default=None)),
                    "allowance": usage_summary(db, ws),
                    "next_delete_at": _iso(next_delete.get(ws.id)),
                    **by_account[ws.id].out(),
                }
            )
        activity = _activity(db, since, account, who)
        db.commit()

    return {
        "generated_at": now.isoformat(),
        "days": days,
        "totals": {
            **total.out(),
            "accounts": len(accounts),
            "signups": sum(signups_by_day.values()),
            "unpriced_calls": unpriced,
        },
        "by_day": [
            {
                "date": day.isoformat(),
                "cost_usd": round(t.cost, 6),
                "reviews": t.reviews,
                "questions": t.questions,
                "signups": signups_by_day[day],
            }
            for day, t in by_day.items()
        ],
        "accounts": accounts,
        "activity": activity,
        "disk": _disk(settings.storage_dir),
        "retention_hours": settings.retention_hours,
    }
