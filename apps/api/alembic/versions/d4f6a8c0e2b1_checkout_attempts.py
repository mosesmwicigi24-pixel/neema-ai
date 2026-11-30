"""checkout_attempts — one row, and one hub request id, per confirmed checkout

Revision ID: d4f6a8c0e2b1
Revises: c3e5a7b9d1f2
Create Date: 2026-11-30
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d4f6a8c0e2b1"
down_revision: Union[str, Sequence[str], None] = "c3e5a7b9d1f2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE IF NOT EXISTS checkout_attempts (
            id                UUID PRIMARY KEY,
            client_request_id VARCHAR(64)  NOT NULL UNIQUE,
            channel           VARCHAR(20)  NOT NULL DEFAULT 'whatsapp',
            store_key         VARCHAR(80)  NOT NULL,
            person_id         UUID REFERENCES persons(id) ON DELETE SET NULL,
            buyer_phone       VARCHAR(30),
            fingerprint       VARCHAR(40)  NOT NULL,
            state             VARCHAR(16)  NOT NULL DEFAULT 'pending',
            accepted_total    NUMERIC(14, 2),
            accepted_currency VARCHAR(3),
            delivery          JSONB,
            request           JSONB,
            result            JSONB,
            hub_order_id      INTEGER,
            hub_order_number  VARCHAR(40),
            review            JSONB,
            tries             INTEGER      NOT NULL DEFAULT 0,
            last_error        TEXT,
            lease_until       TIMESTAMPTZ,
            created_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
            completed_at      TIMESTAMPTZ
        )
    """)
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_checkout_attempts_open "
               "ON checkout_attempts (channel, store_key) WHERE state = 'pending'")
    op.execute("CREATE INDEX IF NOT EXISTS ix_checkout_attempts_thread "
               "ON checkout_attempts (channel, store_key, created_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS checkout_attempts")
