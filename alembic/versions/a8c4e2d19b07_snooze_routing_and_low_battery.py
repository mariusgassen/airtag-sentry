"""snooze, per-object notification routing, and low-battery alerts

Revision ID: a8c4e2d19b07
Revises: f1a2b3c4d5e6
Create Date: 2026-12-12 16:45:00.000000

Adds per-object alert snooze (`alerts_snoozed_until`) and channel routing
(`notify_telegram`, `notify_webpush`) to both `airtags` and `owner_devices`
(maintaining AirTag/owner-device parity per CLAUDE.md), plus the account-wide
`notify_on_low_battery` toggle on `settings`.
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'a8c4e2d19b07'
down_revision: Union[str, Sequence[str], None] = 'f1a2b3c4d5e6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE airtags
            ADD COLUMN alerts_snoozed_until TIMESTAMPTZ,
            ADD COLUMN notify_telegram BOOLEAN NOT NULL DEFAULT true,
            ADD COLUMN notify_webpush BOOLEAN NOT NULL DEFAULT true
        """
    )
    op.execute(
        """
        ALTER TABLE owner_devices
            ADD COLUMN alerts_snoozed_until TIMESTAMPTZ,
            ADD COLUMN notify_telegram BOOLEAN NOT NULL DEFAULT true,
            ADD COLUMN notify_webpush BOOLEAN NOT NULL DEFAULT true
        """
    )
    op.execute(
        "ALTER TABLE settings ADD COLUMN notify_on_low_battery BOOLEAN NOT NULL DEFAULT true"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE settings DROP COLUMN notify_on_low_battery")
    op.execute(
        """
        ALTER TABLE owner_devices
            DROP COLUMN notify_webpush,
            DROP COLUMN notify_telegram,
            DROP COLUMN alerts_snoozed_until
        """
    )
    op.execute(
        """
        ALTER TABLE airtags
            DROP COLUMN notify_webpush,
            DROP COLUMN notify_telegram,
            DROP COLUMN alerts_snoozed_until
        """
    )
