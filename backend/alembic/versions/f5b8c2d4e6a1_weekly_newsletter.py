"""Weekly newsletter: the per-person subscription and unsubscribe token, the on/off switch, issues
and deliveries.

Revision ID: f5b8c2d4e6a1
Revises: e7a1b2c3d4f5
"""

import sqlalchemy as sa

from alembic import op

revision = "f5b8c2d4e6a1"
down_revision = "e7a1b2c3d4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("newsletter", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "users", sa.Column("newsletter_changed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("newsletter_token", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_users_newsletter_token", "users", ["newsletter_token"])

    op.create_table(
        "newsletter_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("changed_by", sa.String(254), nullable=False),
    )
    op.create_table(
        "newsletter_issues",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("week", sa.Date(), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("posts", sa.JSON(), nullable=False),
        sa.Column("detail", sa.String(300), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_count", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
    )
    op.create_table(
        "newsletter_deliveries",
        sa.Column(
            "issue_id",
            sa.Uuid(),
            sa.ForeignKey("newsletter_issues.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
    )
    op.create_index("ix_newsletter_deliveries_user_id", "newsletter_deliveries", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_newsletter_deliveries_user_id", table_name="newsletter_deliveries")
    op.drop_table("newsletter_deliveries")
    op.drop_table("newsletter_issues")
    op.drop_table("newsletter_state")
    op.drop_constraint("uq_users_newsletter_token", "users", type_="unique")
    op.drop_column("users", "newsletter_token")
    op.drop_column("users", "newsletter_changed_at")
    op.drop_column("users", "newsletter")
