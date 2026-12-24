"""The per-domain rate limit shared by all workers (#96): table `crawl_slots`

Working state only: a hash of the domain, the request in flight and two times. Dropping the table
loses nothing but the current waits.

Revision ID: c7d1f4a82e56
Revises: b6e2d9f4a713
Create Date: 2026-12-24 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c7d1f4a82e56"
down_revision: str | None = "b6e2d9f4a713"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "crawl_slots",
        sa.Column("domain_hash", sa.String(length=64), nullable=False),
        sa.Column("holder", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_request_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("domain_hash", name=op.f("pk_crawl_slots")),
    )


def downgrade() -> None:
    op.drop_table("crawl_slots")
