"""Remind later: put-off reminders (D108).

Adds `occurrences.remind_at` (set while a sent reminder is put off: when it comes back) and
`occurrences.put_off_count` (how often it was put off), plus a partial index for the
scheduler's "put-off reminders that are due" query. Existing rows: NULL and 0.

Downgrade drops both columns; a reminder that is put off at that moment stays `sent` without
a message, so the old code's crash recovery re-posts it within a minute.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("occurrences", sa.Column("remind_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "occurrences",
        sa.Column("put_off_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.create_index(
        "ix_occurrences_remind_at",
        "occurrences",
        ["remind_at"],
        unique=False,
        postgresql_where=sa.text("status = 'sent' AND remind_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "ix_occurrences_remind_at",
        table_name="occurrences",
        postgresql_where=sa.text("status = 'sent' AND remind_at IS NOT NULL"),
    )
    op.drop_column("occurrences", "put_off_count")
    op.drop_column("occurrences", "remind_at")
