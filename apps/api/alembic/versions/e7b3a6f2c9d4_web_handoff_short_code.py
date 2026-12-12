"""Add an optional lookup digest for short WhatsApp enquiry codes.

Revision ID: e7b3a6f2c9d4
Revises: f6c2a9b3d1e4
"""

import sqlalchemy as sa
from alembic import op

revision = "e7b3a6f2c9d4"
down_revision = "f6c2a9b3d1e4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("web_handoffs", sa.Column("short_proof_digest", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_web_handoffs_short_proof_digest", "web_handoffs", ["short_proof_digest"])


def downgrade():
    op.drop_constraint("uq_web_handoffs_short_proof_digest", "web_handoffs", type_="unique")
    op.drop_column("web_handoffs", "short_proof_digest")
