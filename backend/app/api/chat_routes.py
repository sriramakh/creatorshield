"""Chat about a finished review ("Ask Caegis"). See app.chat for what the model is given."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app import ai_costs
from app.accounts import TRIAL_PLAN, workspace_open
from app.api.routes import _get, current, serialize
from app.billing.usage import _workspace_for_update, closed_message, usage_window, used_in_cycle
from app.chat import MAX_HISTORY_MESSAGES, ChatError, build_context, get_chat_provider
from app.config import get_settings
from app.db import get_db
from app.models import ChatMessage, UsageEvent, Workspace
from app.policies.kb import get_kb

router = APIRouter(prefix="/api")
DB = Annotated[Session, Depends(get_db)]


class ChatQuestion(BaseModel):
    question: str


def _message(m: ChatMessage) -> dict[str, Any]:
    return {
        "id": str(m.id),
        "role": m.role,
        "content": m.content,
        "created_at": m.created_at.isoformat(),
    }


def _limit(ws: Workspace) -> int | None:
    """Questions allowed in the usage window: None for plans without a review limit."""
    if ws.review_limit is None:
        return None
    settings = get_settings()
    return (
        settings.chat_trial_questions if ws.plan == TRIAL_PLAN else settings.chat_monthly_questions
    )


def _quota(db: Session, ws: Workspace) -> dict[str, Any]:
    start, end = usage_window(ws)
    return {
        "used": used_in_cycle(db, ws, start, end, kind="chat"),
        "limit": _limit(ws),
        "trial": ws.plan == TRIAL_PLAN,
        "resets_on": None if ws.plan == TRIAL_PLAN else end.isoformat(),
    }


def _workspace(db: Session) -> Workspace:
    ws_id = db.info.get("workspace_id")
    ws = db.get(Workspace, uuid.UUID(str(ws_id))) if ws_id else None
    if ws is None:
        raise HTTPException(401, "Sign in to continue.")
    return ws


def _history(db: Session, analysis_id: uuid.UUID) -> list[ChatMessage]:
    return list(
        db.scalars(
            select(ChatMessage)
            .where(ChatMessage.analysis_id == analysis_id)
            .order_by(ChatMessage.created_at, ChatMessage.role.desc())
        )
    )


def _limit_message(ws: Workspace, limit: int, resets_on: datetime) -> str:
    if ws.plan == TRIAL_PLAN:
        return (
            f"You've used the {limit} questions in your free trial. Subscribe at "
            f"{get_settings().pricing_url} to keep asking."
        )
    return (
        f"You've used all {limit} questions for this billing cycle. They reset on "
        f"{resets_on.day} {resets_on:%B %Y}."
    )


@router.get("/analyses/{analysis_id}/chat")
def get_chat(analysis_id: uuid.UUID, db: DB) -> dict[str, Any]:
    analysis = _get(db, analysis_id)
    ws = _workspace(db)
    return {
        "enabled": get_chat_provider(get_settings()) is not None,
        "ready": analysis.status == "completed",
        "messages": [_message(m) for m in _history(db, analysis.id)],
        **_quota(db, ws),
    }


@router.post("/analyses/{analysis_id}/chat")
def ask(analysis_id: uuid.UUID, body: ChatQuestion, db: DB) -> dict[str, Any]:
    settings = get_settings()
    provider = get_chat_provider(settings)
    if provider is None:
        raise HTTPException(503, "Chat isn't available on this deployment.")
    question = body.question.strip()
    if not question:
        raise HTTPException(422, "Type a question first.")
    if len(question) > settings.chat_max_question_chars:
        raise HTTPException(
            422, f"Keep questions under {settings.chat_max_question_chars} characters."
        )
    analysis = _get(db, analysis_id)
    if analysis.status != "completed":
        raise HTTPException(409, "You can ask about this review once it has finished.")

    # Count the question first, holding the workspace lock, so two tabs cannot both take the last
    # one. A question that gets no answer is refunded below.
    ws = _workspace_for_update(db)
    if not workspace_open(ws, datetime.now(UTC)):
        raise HTTPException(402, closed_message(ws))
    limit = _limit(ws)
    start, end = usage_window(ws)
    if limit is not None and used_in_cycle(db, ws, start, end, kind="chat") >= limit:
        raise HTTPException(402, _limit_message(ws, limit, end))
    event = UsageEvent(workspace_id=ws.id, analysis_id=analysis.id, kind="chat")
    asked = ChatMessage(analysis_id=analysis.id, role="user", content=question)
    db.add_all([event, asked])
    db.commit()

    analysis = current(db, _get(db, analysis_id))
    review = serialize(analysis).model_dump(mode="json")
    context = build_context(review, analysis.ai_output, get_kb(str(settings.policy_kb_path)))
    history = [
        {"role": m.role, "content": m.content}
        for m in _history(db, analysis.id)[-MAX_HISTORY_MESSAGES:]
    ]
    db.commit()  # no transaction stays open while the model answers

    try:
        reply = provider.answer(context, history)
    except ChatError as exc:
        db.execute(delete(ChatMessage).where(ChatMessage.id == asked.id))
        db.execute(delete(UsageEvent).where(UsageEvent.id == event.id))
        db.commit()
        raise HTTPException(502, exc.user_message) from exc

    still_there = db.scalar(select(ChatMessage.id).where(ChatMessage.id == asked.id))
    if still_there is None:  # the review was deleted while the model answered
        raise HTTPException(404, "Analysis not found.")
    answer = ChatMessage(
        analysis_id=analysis.id, role="assistant", content=reply.text, model=reply.model[:64]
    )
    db.add(answer)
    ai_costs.record(db, kind="chat", model=reply.model, usage=reply.usage, analysis_id=analysis.id)
    db.commit()
    return {
        "messages": [_message(asked), _message(answer)],
        **_quota(db, _workspace(db)),
    }
