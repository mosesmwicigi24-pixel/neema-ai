"""Persist website enquiries with sender-bound WhatsApp handoffs.

Revision ID: f6c2a9b3d1e4
Revises: e5a7b9c1d3f2
"""

from alembic import op

revision = "f6c2a9b3d1e4"
down_revision = "e5a7b9c1d3f2"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS web_handoffs (
            id UUID PRIMARY KEY,
            source_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            reference VARCHAR(24) NOT NULL UNIQUE,
            expected_phone VARCHAR(16) NOT NULL,
            enquiry TEXT NOT NULL,
            cart_code VARCHAR(11),
            nonce UUID,
            expires_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL,
            verified_at TIMESTAMPTZ,
            verified_wa_id VARCHAR(30),
            verified_message_id VARCHAR(200),
            hub_due_at TIMESTAMPTZ,
            hub_attempts INTEGER NOT NULL DEFAULT 0,
            hub_lead_id INTEGER,
            hub_customer_id INTEGER,
            hub_identity_status VARCHAR(16)
        )
    """)
    op.execute("CREATE INDEX IF NOT EXISTS ix_web_handoffs_sender ON web_handoffs (verified_wa_id, verified_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_web_handoffs_hub_due ON web_handoffs (hub_due_at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_web_handoffs_source ON web_handoffs (source_id, created_at)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_web_handoffs_pending_source "
               "ON web_handoffs (source_id) WHERE verified_at IS NULL")


def downgrade():
    op.drop_table("web_handoffs")
