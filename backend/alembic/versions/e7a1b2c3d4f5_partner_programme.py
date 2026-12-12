"""Caegis Club partner programme: partners, their sessions, link clicks, referrals, commissions and
monthly statements.

Revision ID: e7a1b2c3d4f5
Revises: d4e8f2a6b1c9
"""

import sqlalchemy as sa

from alembic import op

revision = "e7a1b2c3d4f5"
down_revision = "d4e8f2a6b1c9"
branch_labels = None
depends_on = None


def _ts(name: str, nullable: bool = False) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _partner_fk() -> sa.Column:
    return sa.Column(
        "partner_id", sa.Uuid(), sa.ForeignKey("partners.id", ondelete="CASCADE"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "partners",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _ts("created_at"),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("company", sa.String(200), nullable=False),
        sa.Column("country", sa.String(2), nullable=False),
        sa.Column("audience", sa.Text(), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("google_sub", sa.String(64), nullable=True, unique=True),
        _ts("terms_accepted_at", True),
        _ts("last_login_at", True),
        sa.Column("payout_name", sa.String(200), nullable=False),
        sa.Column("payout_method", sa.String(32), nullable=False),
        sa.Column("payout_details_enc", sa.Text(), nullable=False),
        sa.Column("tax_id_enc", sa.Text(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=False),
    )
    op.create_index("ix_partners_email", "partners", ["email"], unique=True)
    op.create_index("ix_partners_code", "partners", ["code"], unique=True)

    op.create_table(
        "partner_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        _ts("created_at"),
        _ts("expires_at"),
        _ts("last_seen_at"),
        _partner_fk(),
    )
    op.create_index("ix_partner_sessions_expires_at", "partner_sessions", ["expires_at"])
    op.create_index("ix_partner_sessions_partner_id", "partner_sessions", ["partner_id"])

    op.create_table(
        "partner_clicks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _partner_fk(),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("visitor", sa.String(64), nullable=False),
        sa.UniqueConstraint("partner_id", "day", "visitor"),
    )
    op.create_index("ix_partner_clicks_partner_id", "partner_clicks", ["partner_id"])

    op.create_table(
        "referrals",
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _partner_fk(),
        _ts("created_at"),
        sa.Column("source", sa.String(16), nullable=False),
        _ts("first_paid_at", True),
    )
    op.create_index("ix_referrals_partner_id", "referrals", ["partner_id"])

    op.create_table(
        "partner_statements",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _ts("created_at"),
        _partner_fk(),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("paying_accounts", sa.Integer(), nullable=False),
        sa.Column("tier_bps", sa.Integer(), nullable=False),
        sa.Column("earned_minor", sa.BigInteger(), nullable=False),
        sa.Column("carried_in_minor", sa.BigInteger(), nullable=False),
        sa.Column("total_minor", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("due_on", sa.Date(), nullable=True),
        _ts("paid_at", True),
        sa.Column("paid_reference", sa.String(200), nullable=False),
        _ts("owner_reminded_at", True),
        sa.UniqueConstraint("partner_id", "month", "currency"),
    )
    op.create_index("ix_partner_statements_partner_id", "partner_statements", ["partner_id"])

    op.create_table(
        "partner_commissions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _ts("created_at"),
        _partner_fk(),
        sa.Column(
            "workspace_id",
            sa.Uuid(),
            sa.ForeignKey("workspaces.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("reference", sa.String(100), nullable=False, unique=True),
        sa.Column("original", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        _ts("paid_at"),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("gross_minor", sa.BigInteger(), nullable=False),
        sa.Column("net_minor", sa.BigInteger(), nullable=False),
        sa.Column("account_month", sa.Integer(), nullable=False),
        sa.Column("agency", sa.Boolean(), nullable=False),
        sa.Column("rate_bps", sa.Integer(), nullable=True),
        sa.Column("commission_minor", sa.BigInteger(), nullable=True),
        sa.Column(
            "statement_id",
            sa.Uuid(),
            sa.ForeignKey("partner_statements.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.create_index("ix_partner_commissions_partner_id", "partner_commissions", ["partner_id"])
    op.create_index("ix_partner_commissions_workspace_id", "partner_commissions", ["workspace_id"])
    op.create_index("ix_partner_commissions_month", "partner_commissions", ["month"])
    op.create_index("ix_partner_commissions_statement_id", "partner_commissions", ["statement_id"])


def downgrade() -> None:
    op.drop_table("partner_commissions")
    op.drop_table("partner_statements")
    op.drop_table("referrals")
    op.drop_table("partner_clicks")
    op.drop_table("partner_sessions")
    op.drop_table("partners")
