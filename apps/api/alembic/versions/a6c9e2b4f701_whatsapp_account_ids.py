"""Widen stored WhatsApp business-scoped account IDs to their full length."""

import sqlalchemy as sa

from alembic import op

revision = "a6c9e2b4f701"
down_revision = "f6c2a9b3d1e4"
branch_labels = None
depends_on = None

_FIELDS = (("calls", 64), ("conversations", 128), ("identities", 128), ("messages", 128))


def upgrade():
    for table, old_length in _FIELDS:
        op.alter_column(table, "external_id", existing_type=sa.String(old_length), type_=sa.String(131))


def downgrade():
    # PostgreSQL rejects a narrowing operation if stored IDs no longer fit.
    for table, old_length in reversed(_FIELDS):
        op.alter_column(table, "external_id", existing_type=sa.String(131), type_=sa.String(old_length))
