"""hub_event_inbox — every hub lifecycle event, on disk before it is acknowledged

Revision ID: e5a7b9c1d3f2
Revises: d4f6a8c0e2b1
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e5a7b9c1d3f2"
down_revision: Union[str, Sequence[str], None] = "d4f6a8c0e2b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS hub_event_inbox (
            id              VARCHAR(160) PRIMARY KEY,
            type            VARCHAR(60)  NOT NULL DEFAULT '',
            payload         JSONB        NOT NULL DEFAULT '{}'::jsonb,
            hub_order_id    INTEGER,
            order_number    VARCHAR(40),
            occurred_at     TIMESTAMPTZ,
            received_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
            state           VARCHAR(16)  NOT NULL DEFAULT 'received',
            effect          VARCHAR(24),
            effect_detail   JSONB,
            notify          VARCHAR(16)  NOT NULL DEFAULT 'pending',
            notify_detail   JSONB,
            attempts        INTEGER      NOT NULL DEFAULT 0,
            next_attempt_at TIMESTAMPTZ,
            lease_until     TIMESTAMPTZ,
            last_error      TEXT,
            updated_at      TIMESTAMPTZ  NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_hub_event_inbox_due ON hub_event_inbox (state, next_attempt_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_hub_event_inbox_order ON hub_event_inbox (hub_order_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_hub_event_inbox_number ON hub_event_inbox (order_number)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS hub_event_inbox")
