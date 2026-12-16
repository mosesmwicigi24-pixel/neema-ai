"""Add shared review status to recorded calls."""

import sqlalchemy as sa
from alembic import op

revision = "d5f9b2a3c704"
down_revision = "c4e8a1f2b603"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("calls", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("calls", sa.Column("reviewed_by_agent_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_calls_reviewed_by_agent", "calls", "agents",
                          ["reviewed_by_agent_id"], ["id"], ondelete="SET NULL")


def downgrade():
    op.drop_constraint("fk_calls_reviewed_by_agent", "calls", type_="foreignkey")
    op.drop_column("calls", "reviewed_by_agent_id")
    op.drop_column("calls", "reviewed_at")
