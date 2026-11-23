"""Daily rules become weekly rules on every day (D99, D100).

Every stored `{"type": "daily", …}` rule (open, done and deleted to-dos alike) becomes
`{"type": "weekly", "weekdays": [mon…sun], …}`; all other keys (times, start, end,
suspended) stay as they are. The schedule doesn't change, so occurrences are left alone.

Downgrade does nothing: code from before 0004 reads weekly rules, so converted rows simply
stay weekly (an every-day weekly rule describes and fires exactly like the daily one did).

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-17
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

ALL_DAYS = '["mon", "tue", "wed", "thu", "fri", "sat", "sun"]'


def upgrade() -> None:
    result = op.get_bind().execute(
        sa.text(
            "UPDATE todos SET recurrence = recurrence "
            "|| jsonb_build_object('type', 'weekly', 'weekdays', CAST(:days AS jsonb)) "
            "WHERE recurrence ->> 'type' = 'daily'"
        ),
        {"days": ALL_DAYS},
    )
    log.info("Converted %d daily rule(s) to weekly rules on every day.", result.rowcount)


def downgrade() -> None:
    """Nothing to undo (see the module docstring)."""
