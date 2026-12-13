"""ORM models.

Personal-data minimisation: we do not store uploader identity, IP addresses or
the original filename (only its extension). Captions/hashtags are stored because
they are analysed; everything is removed by deletion or retention expiry.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from app.db import Base
from app.tenancy import WORKSPACE_DEFAULT_SQL


def utcnow() -> datetime:
    return datetime.now(UTC)


class TenantMixin:
    """Customer data: owned by one workspace, isolated by row-level security (app.tenancy).

    ``workspace_id`` is filled in by the database from the transaction's workspace, so code that
    creates rows never sets it, and cannot set it to another workspace (the policy check refuses).
    """

    @declared_attr
    def workspace_id(cls) -> Mapped[uuid.UUID]:  # noqa: N805
        return mapped_column(
            Uuid,
            ForeignKey("workspaces.id", ondelete="CASCADE"),
            index=True,
            nullable=False,
            server_default=text(WORKSPACE_DEFAULT_SQL),
        )


class Analysis(TenantMixin, Base):
    __tablename__ = "analyses"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)

    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(64), default="queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    platform: Mapped[str] = mapped_column(String(32))
    language: Mapped[str] = mapped_column(String(8))
    caption: Mapped[str] = mapped_column(Text, default="")
    hashtags: Mapped[list[str]] = mapped_column(JSON, default=list)

    file_ext: Mapped[str] = mapped_column(String(8))
    content_type: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_deleted: Mapped[bool] = mapped_column(Boolean, default=False)

    # Where the content came from. "upload" = user file; otherwise imported from a
    # connected account through the platform's official API.
    source: Mapped[str] = mapped_column(String(16), default="upload", server_default="upload")
    # full_video | caption_thumbnail (IG file withheld) | metadata_only (YouTube)
    # | cross_checked (owner file compared with the published post)
    analysis_mode: Mapped[str] = mapped_column(
        String(24), default="full_video", server_default="full_video"
    )
    # True once the creator attaches their own file to an imported post.
    owner_supplied_media: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_connections.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    source_title: Mapped[str | None] = mapped_column(String(300), nullable=True)

    sponsorship: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Audience markets whose advertising guidance applies (IN, US, UK). Null on
    # reviews created before markets existed: read as the configured default.
    markets: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # The sponsor's brief (app.analysis.brief.BriefSpec) and how the content measured up.
    brief: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    brief_check: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Publish-readiness verdict (ready | review | fix_first), kept in step with the
    # findings so lists and insights do not have to load them.
    readiness_verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)

    # Optional client / account name (agency use). Groups the catalogue so a match
    # with another client's footage can be told apart from the same client's reposts.
    client_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Provenance facts: third-party cues, catalogue matches, music / web / YouTube
    # lookups and rights-ledger coverage (see app.provenance).
    provenance: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    media_info: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # transcript segments, frames, OCR, audio analysis
    extraction: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    ai_provider: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ai_model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mock_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ai_status_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    policy_kb_version: Mapped[str | None] = mapped_column(String(32), nullable=True)

    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    context_assessment: Mapped[str | None] = mapped_column(Text, nullable=True)
    risk_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    limitations: Mapped[list[str]] = mapped_column(JSON, default=list)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # Schema-valid AI output before server-side validation/merging (audit trail).
    ai_output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    findings: Mapped[list[Finding]] = relationship(
        back_populates="analysis",
        cascade="all, delete-orphan",
        order_by="Finding.sort_order",
    )


class Finding(TenantMixin, Base):
    __tablename__ = "findings"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    analysis_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("analyses.id", ondelete="CASCADE"), index=True
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    source: Mapped[str] = mapped_column(String(16))  # deterministic | ai
    category: Mapped[str] = mapped_column(String(48))
    finding_type: Mapped[str] = mapped_column(String(32))
    severity: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(300))
    explanation: Mapped[str] = mapped_column(Text)
    suggested_action: Mapped[str] = mapped_column(Text)
    start_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    policy_rule_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    context_exception: Mapped[str | None] = mapped_column(Text, nullable=True)
    requires_human_review: Mapped[bool] = mapped_column(Boolean, default=True)
    validation_notes: Mapped[list[str]] = mapped_column(JSON, default=list)
    rights_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    rights_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    analysis: Mapped[Analysis] = relationship(back_populates="findings")


class PlatformConnection(TenantMixin, Base):
    """An account connected through official OAuth. Tokens are stored encrypted."""

    __tablename__ = "platform_connections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    platform: Mapped[str] = mapped_column(String(16))  # instagram | youtube
    external_id: Mapped[str] = mapped_column(String(64))  # IG user id / YT channel id
    display_name: Mapped[str] = mapped_column(String(200))
    account_meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=list)
    access_token_enc: Mapped[str] = mapped_column(Text)
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    token_issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RightsRecord(TenantMixin, Base):
    """One entry in the rights ledger: something the creator owns, licensed or agreed.

    ``match_terms`` are the handles, names, labels or domains that identify the
    counterparty in content (e.g. "@studio_x", "Epidemic Sound", "Star Sports").
    """

    __tablename__ = "rights_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    # own_channel | creator_permission | music_license | footage_license | brand_agreement
    kind: Mapped[str] = mapped_column(String(32), index=True)
    counterparty: Mapped[str] = mapped_column(String(200))
    match_terms: Mapped[list[str]] = mapped_column(JSON, default=list)
    platforms: Mapped[list[str]] = mapped_column(JSON, default=list)  # empty = all
    client_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    valid_from: Mapped[date | None] = mapped_column(Date, nullable=True)
    valid_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    reference: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    proof_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    proof_content_type: Mapped[str | None] = mapped_column(String(64), nullable=True)


class MediaFingerprint(TenantMixin, Base):
    """Compact, non-reversible fingerprint of a video (no frames or audio are kept)."""

    __tablename__ = "media_fingerprints"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # analysis = fingerprint of a reviewed video; catalogue = indexed past post
    source: Mapped[str] = mapped_column(String(16))
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True, index=True
    )
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("platform_connections.id", ondelete="CASCADE"), nullable=True
    )
    owner_label: Mapped[str] = mapped_column(String(100))
    platform: Mapped[str | None] = mapped_column(String(32), nullable=True)
    title: Mapped[str | None] = mapped_column(String(300), nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    frame_step: Mapped[float] = mapped_column(Float)
    # 64-bit difference hashes (None = blank/low-detail frame)
    frame_hashes: Mapped[list[str | None]] = mapped_column(JSON, default=list)
    audio_step: Mapped[float] = mapped_column(Float, default=0.0)
    audio_fp: Mapped[list[int]] = mapped_column(JSON, default=list)  # Chromaprint raw


class PaidLookup(TenantMixin, Base):
    """Every paid third-party call (or cache hit) - drives the monthly budget cap."""

    __tablename__ = "paid_lookups"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    service: Mapped[str] = mapped_column(String(32))  # music_id | web_detection
    provider: Mapped[str] = mapped_column(String(32))
    units: Mapped[int] = mapped_column(Integer, default=1)
    est_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    cache_key: Mapped[str] = mapped_column(String(64), index=True)
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    response: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AgencyBinding(Base):
    """Permanent ownership marker for a dedicated pilot database."""

    __tablename__ = "agency_binding"
    __table_args__ = (CheckConstraint("id = 1", name="single_agency"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    agency_id: Mapped[str] = mapped_column(Text, nullable=False)


class BrandBrief(TenantMixin, Base):
    """A saved sponsor brief that reviews can be checked against."""

    __tablename__ = "brand_briefs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    name: Mapped[str] = mapped_column(String(120))
    brand: Mapped[str] = mapped_column(String(120), default="")
    spec: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class WorkspaceSettings(Base):
    """Preferences of one workspace (one row per workspace, created on first use)."""

    __tablename__ = "workspace_settings"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        primary_key=True,
        server_default=text(WORKSPACE_DEFAULT_SQL),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    # creator = one person reviewing their own posts; agency = many clients.
    mode: Mapped[str] = mapped_column(String(16), default="creator")
    display_name: Mapped[str] = mapped_column(String(120), default="")
    default_platform: Mapped[str] = mapped_column(String(32), default="instagram_reels")
    default_markets: Mapped[list[str]] = mapped_column(JSON, default=list)
    default_language: Mapped[str] = mapped_column(String(8), default="en")
    onboarded: Mapped[bool] = mapped_column(Boolean, default=False)


class AnalysisStat(TenantMixin, Base):
    """Outcome of a completed review, without any of its content.

    Reviews are deleted after the retention period; these rows keep only what
    the insights page needs (date, platform, markets, verdict, risk indicator,
    finding counts and the client label). An explicit delete removes the row.
    """

    __tablename__ = "analysis_stats"

    analysis_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    platform: Mapped[str] = mapped_column(String(32))
    markets: Mapped[list[str]] = mapped_column(JSON, default=list)
    client_label: Mapped[str | None] = mapped_column(String(100), nullable=True)
    analysis_mode: Mapped[str] = mapped_column(String(24), default="full_video")
    risk_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    risk_level: Mapped[str | None] = mapped_column(String(16), nullable=True)
    verdict: Mapped[str | None] = mapped_column(String(16), nullable=True)
    open_findings: Mapped[int] = mapped_column(Integer, default=0)
    severity_counts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)
    # Checklist group (disclosure, community, claims, rights, brief) -> open findings.
    group_counts: Mapped[dict[str, int]] = mapped_column(JSON, default=dict)


# ------------------------------------------------------------------------------- accounts & billing
# These tables have no row-level security: only the auth layer, billing and admin code use them.


class Workspace(Base):
    """A customer: an individual creator or an agency. Owns all of its data (TenantMixin rows)."""

    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    name: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(16), default="creator")  # creator | agency
    # pilot | creator_monthly | creator_yearly | creator_month_pass | manual
    plan: Mapped[str] = mapped_column(String(32), default="manual")
    # active | past_due | halted | cancelled | completed | suspended
    status: Mapped[str] = mapped_column(String(16), default="active")
    # Reviews per monthly usage cycle; None = no limit.
    review_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Usage cycles are calendar months counted from this moment (the first payment).
    cycle_anchor: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # New reviews are accepted until this moment; None = no end (pilot, manual accounts).
    paid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Usage alerts already sent, as "<cycle start ISO>:<80|100>".
    usage_alerts: Mapped[list[str]] = mapped_column(JSON, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")


class User(Base):
    """A person who signs in (Google or an emailed link). Belongs to one workspace."""

    __tablename__ = "users"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)  # lower-case
    name: Mapped[str] = mapped_column(String(200), default="")
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(16), default="owner")  # owner | member
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Weekly newsletter: on for every account until the person unsubscribes (app/newsletter.py).
    newsletter: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    newsletter_changed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Random value in the newsletter's unsubscribe link; made when the first issue is sent.
    newsletter_token: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)


class AuthSession(Base):
    """A signed-in browser. Only a hash of the cookie value is stored."""

    __tablename__ = "auth_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # None for the pilot's shared username/password login.
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    method: Mapped[str] = mapped_column(String(16))  # google | email | password


class LoginToken(Base):
    """A single-use sign-in link sent by email. Only a hash of the token is stored."""

    __tablename__ = "login_tokens"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("users.id", ondelete="CASCADE"))


class BillingSubscription(Base):
    """A Razorpay subscription, or a one-time payment that bought a period of access."""

    __tablename__ = "billing_subscriptions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sub_... or pay_...
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    kind: Mapped[str] = mapped_column(String(16))  # subscription | one_time
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True, index=True
    )
    plan_id: Mapped[str] = mapped_column(String(64), default="")
    plan: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(24), default="created")
    email: Mapped[str] = mapped_column(String(254), default="")
    contact: Mapped[str] = mapped_column(String(32), default="")
    current_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_payment_id: Mapped[str] = mapped_column(String(64), default="")
    amount_paise: Mapped[int] = mapped_column(BigInteger, default=0)


class BillingEvent(Base):
    """Every verified webhook delivery, kept for audit and to ignore repeats."""

    __tablename__ = "billing_events"

    id: Mapped[str] = mapped_column(String(80), primary_key=True)  # x-razorpay-event-id
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    event: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str] = mapped_column(Text, default="")


class UsageEvent(TenantMixin, Base):
    """One counted review. Kept after the review itself is deleted, so usage survives retention."""

    __tablename__ = "usage_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    kind: Mapped[str] = mapped_column(String(16), default="review")


class EmailLog(Base):
    """Emails the app sent or tried to send. Never stores the body (it can hold sign-in links)."""

    __tablename__ = "email_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    to: Mapped[str] = mapped_column(String(254))
    kind: Mapped[str] = mapped_column(String(48))
    subject: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16))  # sent | failed | skipped
    detail: Mapped[str] = mapped_column(Text, default="")


# ------------------------------------------------------------------------------ chat & AI costs


class ChatMessage(TenantMixin, Base):
    """One question or answer in the chat about a review. Deleted with the review."""

    __tablename__ = "chat_messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    analysis_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("analyses.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    role: Mapped[str] = mapped_column(String(16))  # user | assistant
    content: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)


class AiUsage(TenantMixin, Base):
    """Tokens and estimated cost of one AI call (a review or a chat answer), without content.

    Kept for USAGE_STATS_RETENTION_DAYS after the review is deleted, so real costs can be measured.
    """

    __tablename__ = "ai_usage"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    analysis_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    kind: Mapped[str] = mapped_column(String(16))  # review | chat
    model: Mapped[str] = mapped_column(String(64))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cached_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)


# ------------------------------------------------------------------------------- partner programme
# Caegis Club partners (app/partners.py). No row-level security: only partner and admin code
# use these tables.


class Partner(Base):
    """Someone who refers customers for commission. Separate from customer accounts (users)."""

    __tablename__ = "partners"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)  # lower-case
    name: Mapped[str] = mapped_column(String(200), default="")
    company: Mapped[str] = mapped_column(String(200), default="")
    country: Mapped[str] = mapped_column(String(2), default="")  # IN | US | GB | ... ("" unknown)
    audience: Mapped[str] = mapped_column(Text, default="")  # how they plan to share Caegis
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)  # upper-case
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | suspended
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    terms_accepted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Payout details, encrypted with TOKEN_ENCRYPTION_KEY (app.integrations.common).
    payout_name: Mapped[str] = mapped_column(String(200), default="")
    payout_method: Mapped[str] = mapped_column(String(32), default="")
    payout_details_enc: Mapped[str] = mapped_column(Text, default="")
    tax_id_enc: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")


class PartnerSession(Base):
    """A signed-in partner browser. Only a hash of the cookie value is stored."""

    __tablename__ = "partner_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )


class PartnerClick(Base):
    """One visitor following a partner link on one day (an anonymous hash, not the address)."""

    __tablename__ = "partner_clicks"
    __table_args__ = (UniqueConstraint("partner_id", "day", "visitor"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[date] = mapped_column(Date)
    visitor: Mapped[str] = mapped_column(String(64))


class Referral(Base):
    """Which partner a customer account is credited to (at most one, never changed by a click)."""

    __tablename__ = "referrals"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True
    )
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    source: Mapped[str] = mapped_column(String(16))  # link | code | checkout | signin | admin
    first_paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PartnerCommission(Base):
    """One payment (or refund) by a referred account and the partner's share of it.

    The rate and commission are set when the month closes (app.partners.close_months), because the
    tier depends on how many referred accounts paid that month.
    """

    __tablename__ = "partner_commissions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # "<provider>:<payment, refund or adjustment id>": each one is counted once.
    reference: Mapped[str] = mapped_column(String(100), unique=True)
    original: Mapped[str] = mapped_column(
        String(100), default=""
    )  # refunds: the payment's reference
    kind: Mapped[str] = mapped_column(String(16))  # payment | refund | manual
    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    month: Mapped[date] = mapped_column(Date, index=True)  # first day of paid_at's month (UTC)
    currency: Mapped[str] = mapped_column(String(3))
    gross_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    net_minor: Mapped[int] = mapped_column(BigInteger, default=0)  # after tax and payment fees
    account_month: Mapped[int] = mapped_column(Integer, default=1)  # 1 = the first paid month
    agency: Mapped[bool] = mapped_column(Boolean, default=False)
    rate_bps: Mapped[int | None] = mapped_column(Integer, nullable=True)
    commission_minor: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    statement_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("partner_statements.id", ondelete="SET NULL"), nullable=True, index=True
    )


class PartnerStatement(Base):
    """A partner's commission for one month in one currency.

    carried: below the minimum payout, rolled into the next statement; rolled: included in a later
    statement; due: to be paid by ``due_on``; paid: the owner recorded the transfer.
    """

    __tablename__ = "partner_statements"
    __table_args__ = (UniqueConstraint("partner_id", "month", "currency"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    partner_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("partners.id", ondelete="CASCADE"), index=True
    )
    month: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    paying_accounts: Mapped[int] = mapped_column(Integer, default=0)
    tier_bps: Mapped[int] = mapped_column(Integer, default=0)
    earned_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    carried_in_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    total_minor: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(16))  # carried | rolled | due | paid
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    paid_reference: Mapped[str] = mapped_column(String(200), default="")
    owner_reminded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# ------------------------------------------------------------------------------ newsletter


class NewsletterState(Base):
    """One row: whether the weekly newsletter is switched on (an administrator decides)."""

    __tablename__ = "newsletter_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    changed_by: Mapped[str] = mapped_column(String(254), default="")
    # While set (and the switch is off), the newsletter switches itself on once a customer account
    # is created after this moment (app/newsletter.py: auto_switch_on).
    auto_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NewsletterIssue(Base):
    """One week's newsletter. ``week`` is its send date in the newsletter's time zone.

    draft: waiting for its send time (the administrator may add a note or a subject);
    sending: going out, a batch per maintenance pass; sent: everyone got it; skipped: not sent
    (no new articles, or an administrator skipped it).
    """

    __tablename__ = "newsletter_issues"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    week: Mapped[date] = mapped_column(Date, unique=True)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    subject: Mapped[str] = mapped_column(String(200), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    # The articles, fixed when sending starts so every reader gets the same issue.
    posts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    detail: Mapped[str] = mapped_column(String(300), default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sent_count: Mapped[int] = mapped_column(Integer, default=0)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)


class NewsletterDelivery(Base):
    """One person's copy of an issue, so a restart never sends it to them twice."""

    __tablename__ = "newsletter_deliveries"

    issue_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("newsletter_issues.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    status: Mapped[str] = mapped_column(String(16))  # sent | failed | no_articles
