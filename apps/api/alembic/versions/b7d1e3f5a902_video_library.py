"""The video library: every video Neema has read, kept under its own ID."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b7d1e3f5a902"
down_revision = "a6c9e2b4f701"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "video_library",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("code", sa.String(16), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("same_as", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("video_library.id", ondelete="SET NULL"), nullable=True),
        sa.Column("fingerprint", sa.String(1024), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=False, server_default="0"),
        sa.Column("frames", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("has_audio", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("sheet_name", sa.String(80), nullable=True),
        sa.Column("sheet_jpeg", sa.LargeBinary(), nullable=True),
        sa.Column("speech", sa.Text(), nullable=True),
        sa.Column("lang", sa.String(8), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("described_by", sa.String(60), nullable=True),
        sa.Column("first_channel", sa.String(20), nullable=True),
        sa.Column("times_seen", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("code", name="uq_video_library_code"),
        sa.UniqueConstraint("sha256", name="uq_video_library_sha256"),
    )
    op.create_index("ix_video_library_look", "video_library", ["frames", "duration_s"])


def downgrade():
    op.drop_index("ix_video_library_look", table_name="video_library")
    op.drop_table("video_library")
