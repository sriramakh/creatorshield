"""Newsletter: switch itself on when the first customer signs up.

Revision ID: a6c9d3e5f7b2
Revises: f5b8c2d4e6a1
"""

import sqlalchemy as sa

from alembic import op

revision = "a6c9d3e5f7b2"
down_revision = "f5b8c2d4e6a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "newsletter_state", sa.Column("auto_after", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("newsletter_state", "auto_after")
