"""Chat about a review (chat_messages) and the token cost of every AI call (ai_usage).

Revision ID: d4e8f2a6b1c9
Revises: c7d9e1f3a5b7
"""

import sqlalchemy as sa

from alembic import op
from app.tenancy import WORKSPACE_DEFAULT_SQL, tenant_security_ddl

revision = "d4e8f2a6b1c9"
down_revision = "c7d9e1f3a5b7"
branch_labels = None
depends_on = None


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
        "chat_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "analysis_id",
            sa.Uuid(),
            sa.ForeignKey("analyses.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("model", sa.String(64), nullable=True),
        _tenant_column(),
    )
    op.create_index("ix_chat_messages_analysis_id", "chat_messages", ["analysis_id"])
    op.create_index("ix_chat_messages_created_at", "chat_messages", ["created_at"])
    op.create_index("ix_chat_messages_workspace_id", "chat_messages", ["workspace_id"])

    op.create_table(
        "ai_usage",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("model", sa.String(64), nullable=False),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        _tenant_column(),
    )
    op.create_index("ix_ai_usage_created_at", "ai_usage", ["created_at"])
    op.create_index("ix_ai_usage_workspace_id", "ai_usage", ["workspace_id"])

    for stmt in tenant_security_ddl():
        op.execute(sa.text(stmt))


def downgrade() -> None:
    op.drop_table("ai_usage")
    op.drop_table("chat_messages")
