"""Store explicit quote attribution for an existing checkout."""

import sqlalchemy as sa
from alembic import op

revision = "a9513e4c6b08"
down_revision = "d5f9b2a3c704"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "checkout_quote_links",
        sa.Column("checkout_attempt_id", sa.Uuid(), nullable=False),
        sa.Column("quote_id", sa.Uuid(), nullable=False),
        sa.Column("acceptance_message_id", sa.Uuid(), nullable=True),
        sa.Column("linked_by_agent_id", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("linked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("checkout_attempt_id", "quote_id"),
        sa.ForeignKeyConstraint(["checkout_attempt_id"], ["checkout_attempts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["quote_id"], ["customer_quotes.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["acceptance_message_id"], ["messages.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["linked_by_agent_id"], ["agents.id"], ondelete="SET NULL"),
    )
    op.create_index("ix_checkout_quote_links_quote_id", "checkout_quote_links", ["quote_id"])


def downgrade():
    op.drop_index("ix_checkout_quote_links_quote_id", table_name="checkout_quote_links")
    op.drop_table("checkout_quote_links")
