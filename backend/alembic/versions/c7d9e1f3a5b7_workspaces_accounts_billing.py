"""Workspaces, accounts and billing; row-level security between workspaces.

Existing data becomes the pilot workspace (app.tenancy.DEFAULT_WORKSPACE_ID). Every tenant table gets a
``workspace_id`` (filled from the transaction's workspace by default) and a row-level-security policy,
and the app's connections switch to the ``creatorshield_app`` role, which those policies apply to.

Revision ID: c7d9e1f3a5b7
Revises: a1c0de5f2b10
"""

import sqlalchemy as sa

from alembic import op
from app.tenancy import DEFAULT_WORKSPACE_ID, WORKSPACE_DEFAULT_SQL, tenant_security_ddl

revision = "c7d9e1f3a5b7"
down_revision = "a1c0de5f2b10"
branch_labels = None
depends_on = None

DEFAULT = str(DEFAULT_WORKSPACE_ID)  # a constant UUID, safe to inline

EXISTING_TENANT_TABLES = (
    "analyses",
    "findings",
    "platform_connections",
    "rights_records",
    "media_fingerprints",
    "paid_lookups",
    "brand_briefs",
    "analysis_stats",
)


def _tenant_column() -> sa.Column:
    return sa.Column(
        "workspace_id",
        sa.Uuid(),
        sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        server_default=sa.text(WORKSPACE_DEFAULT_SQL),
    )


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("plan", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("review_limit", sa.Integer(), nullable=True),
        sa.Column("cycle_anchor", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paid_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("usage_alerts", sa.JSON(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
    )
    op.execute(
        sa.text(
            "INSERT INTO workspaces (id, created_at, updated_at, name, kind, plan, status, review_limit, "
            f"usage_alerts, notes) VALUES ('{DEFAULT}', now(), now(), 'Pilot workspace', 'agency', "
            "'pilot', 'active', NULL, '[]', 'Data from before workspaces existed.')"
        )
    )
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("google_sub", sa.String(64), nullable=True, unique=True),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("is_admin", sa.Boolean(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)
    op.create_index("ix_users_workspace_id", "users", ["workspace_id"])
    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("method", sa.String(16), nullable=False),
    )
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_workspace_id", "auth_sessions", ["workspace_id"])
    op.create_table(
        "login_tokens",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
    )
    op.create_index("ix_login_tokens_expires_at", "login_tokens", ["expires_at"])
    op.create_table(
        "billing_subscriptions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("plan_id", sa.String(64), nullable=False),
        sa.Column("plan", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("contact", sa.String(32), nullable=False),
        sa.Column("current_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_payment_id", sa.String(64), nullable=False),
        sa.Column("amount_paise", sa.BigInteger(), nullable=False),
    )
    op.create_index(
        "ix_billing_subscriptions_workspace_id", "billing_subscriptions", ["workspace_id"]
    )
    op.create_table(
        "billing_events",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("event", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.Text(), nullable=False),
    )
    op.create_index("ix_billing_events_received_at", "billing_events", ["received_at"])
    op.create_table(
        "email_log",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("to", sa.String(254), nullable=False),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("subject", sa.String(300), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False),
    )
    op.create_index("ix_email_log_created_at", "email_log", ["created_at"])
    op.create_table(
        "usage_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        _tenant_column(),
    )
    op.create_index("ix_usage_events_created_at", "usage_events", ["created_at"])
    op.create_index("ix_usage_events_workspace_id", "usage_events", ["workspace_id"])

    # Existing customer data belongs to the pilot workspace.
    for table in EXISTING_TENANT_TABLES:
        op.add_column(table, sa.Column("workspace_id", sa.Uuid(), nullable=True))
        op.execute(sa.text(f"UPDATE {table} SET workspace_id = '{DEFAULT}'"))
        op.alter_column(
            table, "workspace_id", nullable=False, server_default=sa.text(WORKSPACE_DEFAULT_SQL)
        )
        op.create_foreign_key(
            f"fk_{table}_workspace_id",
            table,
            "workspaces",
            ["workspace_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.create_index(f"ix_{table}_workspace_id", table, ["workspace_id"])

    # workspace_settings: one row per workspace instead of a single row with id 1.
    op.add_column("workspace_settings", sa.Column("workspace_id", sa.Uuid(), nullable=True))
    op.execute(sa.text(f"UPDATE workspace_settings SET workspace_id = '{DEFAULT}'"))
    op.drop_constraint("single_workspace", "workspace_settings", type_="check")
    op.drop_constraint("workspace_settings_pkey", "workspace_settings", type_="primary")
    op.drop_column("workspace_settings", "id")
    op.alter_column(
        "workspace_settings",
        "workspace_id",
        nullable=False,
        server_default=sa.text(WORKSPACE_DEFAULT_SQL),
    )
    op.create_primary_key("workspace_settings_pkey", "workspace_settings", ["workspace_id"])
    op.create_foreign_key(
        "fk_workspace_settings_workspace_id",
        "workspace_settings",
        "workspaces",
        ["workspace_id"],
        ["id"],
        ondelete="CASCADE",
    )

    for stmt in tenant_security_ddl():
        op.execute(sa.text(stmt))


def downgrade() -> None:
    raise RuntimeError(
        "This migration merges data into workspaces and cannot be reversed automatically. "
        "Restore the database backup taken before the upgrade."
    )
