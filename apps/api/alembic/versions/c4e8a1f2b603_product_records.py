"""Durable product and campaign records: publisher reels linked to Hub
variants, publications, evidence, campaigns with real windows, confirmed
customer quotes, an audit trail and the paid-read job ledger.

Additive only: new tables, and new nullable / defaulted columns on
video_library. Downgrade drops exactly what this adds.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c4e8a1f2b603"
down_revision = "b7d1e3f5a902"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)


def _id():
    return sa.Column("id", UUID, primary_key=True)


def _video_fk():
    return sa.Column("video_id", UUID, sa.ForeignKey("video_library.id", ondelete="CASCADE"),
                     nullable=False)


def upgrade():
    # video_library: who it belongs to, whether it may be used, what staff approved
    op.add_column("video_library", sa.Column("origin", sa.String(12), nullable=False,
                                             server_default="customer"))
    op.add_column("video_library", sa.Column("status", sa.String(12), nullable=False,
                                             server_default="active"))
    op.add_column("video_library", sa.Column("approved_description", sa.Text(), nullable=True))
    op.add_column("video_library", sa.Column("title", sa.String(200), nullable=True))
    op.add_column("video_library", sa.Column("file_meta", postgresql.JSONB(), nullable=True))
    op.add_column("video_library", sa.Column("verified_at", TS, nullable=True))
    op.add_column("video_library", sa.Column("verified_by", sa.String(120), nullable=True))
    op.add_column("video_library", sa.Column("revision", sa.Integer(), nullable=False,
                                             server_default="0"))

    op.create_table(
        "sales_campaigns",
        _id(),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("offer", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("starts_at", TS, nullable=False),
        sa.Column("ends_at", TS, nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="Africa/Nairobi"),
        sa.Column("scope", sa.String(12), nullable=False, server_default="variants"),
        sa.Column("skus", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("variant_skus", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("categories", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("markets", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("channels", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("stacking", sa.String(12), nullable=False, server_default="best"),
        sa.Column("status", sa.String(12), nullable=False, server_default="draft"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("approved_by", sa.String(120), nullable=True),
        sa.Column("approved_at", TS, nullable=True),
        sa.Column("ended_at", TS, nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.UniqueConstraint("code", name="uq_sales_campaigns_code"),
    )
    op.create_index("ix_sales_campaigns_window", "sales_campaigns", ["status", "starts_at", "ends_at"])

    op.create_table(
        "video_product_links",
        _id(), _video_fk(),
        sa.Column("hub_product_id", sa.String(64), nullable=True),
        sa.Column("product_slug", sa.String(200), nullable=True),
        sa.Column("product_name", sa.String(300), nullable=False),
        sa.Column("variant_id", sa.String(64), nullable=True),
        sa.Column("variant_sku", sa.String(120), nullable=True),
        sa.Column("variant_label", sa.String(200), nullable=True),
        sa.Column("includes", sa.Text(), nullable=True),
        sa.Column("start_s", sa.Float(), nullable=True),
        sa.Column("end_s", sa.Float(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_by", sa.String(120), nullable=True),
        sa.Column("updated_at", TS, nullable=False),
    )
    op.create_index("ix_video_product_links_video", "video_product_links", ["video_id"])
    op.create_index("ix_video_product_links_sku", "video_product_links", ["variant_sku"])

    op.create_table(
        "video_publications",
        _id(), _video_fk(),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("account", sa.String(200), nullable=True),
        sa.Column("post_id", sa.String(120), nullable=True),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("url_key", sa.String(300), nullable=True),
        sa.Column("published_at", TS, nullable=True),
        sa.Column("caption", sa.Text(), nullable=True),
        sa.Column("campaign_id", UUID, sa.ForeignKey("sales_campaigns.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="active"),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("platform", "post_id", name="uq_video_publications_post"),
    )
    op.create_index("ix_video_publications_url", "video_publications", ["url_key"])
    op.create_index("ix_video_publications_video", "video_publications", ["video_id"])

    op.create_table(
        "video_evidence",
        _id(), _video_fk(),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("t_start", sa.Float(), nullable=True),
        sa.Column("t_end", sa.Float(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("scope", sa.String(14), nullable=False, server_default="publisher"),
        sa.Column("owner", sa.String(160), nullable=True),
        sa.Column("source", sa.String(40), nullable=True),
        sa.Column("created_at", TS, nullable=False),
    )
    op.create_index("ix_video_evidence_video", "video_evidence", ["video_id"])

    op.create_table(
        "video_sightings",
        _id(), _video_fk(),
        sa.Column("owner", sa.String(160), nullable=False),
        sa.Column("message_id", sa.String(64), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.UniqueConstraint("video_id", "owner", name="uq_video_sightings_owner"),
    )

    op.create_table(
        "video_match_candidates",
        _id(), _video_fk(),
        sa.Column("candidate_id", UUID, sa.ForeignKey("video_library.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("method", sa.String(12), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
        sa.Column("reviewed_by", sa.String(120), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("reviewed_at", TS, nullable=True),
        sa.UniqueConstraint("video_id", "candidate_id", "method", name="uq_video_match_candidates"),
    )

    op.create_table(
        "customer_quotes",
        _id(),
        sa.Column("owner", sa.String(160), nullable=False),
        sa.Column("conversation_id", UUID, sa.ForeignKey("conversations.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("product_name", sa.String(300), nullable=False),
        sa.Column("hub_product_id", sa.String(64), nullable=True),
        sa.Column("variant_sku", sa.String(120), nullable=True),
        sa.Column("variant_label", sa.String(200), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("included", sa.Text(), nullable=True),
        sa.Column("shipping_terms", sa.Text(), nullable=True),
        sa.Column("valid_until", TS, nullable=True),
        sa.Column("campaign_id", UUID, sa.ForeignKey("sales_campaigns.id", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("video_code", sa.String(16), nullable=True),
        sa.Column("source", sa.String(20), nullable=False, server_default="neema"),
        sa.Column("message_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(12), nullable=False, server_default="confirmed"),
        sa.Column("issued_at", TS, nullable=False),
        sa.Column("created_by", sa.String(120), nullable=True),
    )
    op.create_index("ix_customer_quotes_owner", "customer_quotes", ["owner", "issued_at"])

    op.create_table(
        "record_revisions",
        _id(),
        sa.Column("entity", sa.String(20), nullable=False),
        sa.Column("entity_id", UUID, nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("actor", sa.String(120), nullable=True),
        sa.Column("at", TS, nullable=False),
        sa.Column("before", postgresql.JSONB(), nullable=True),
        sa.Column("after", postgresql.JSONB(), nullable=True),
    )
    op.create_index("ix_record_revisions_entity", "record_revisions", ["entity", "entity_id", "revision"])

    op.create_table(
        "paid_read_jobs",
        _id(),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False, server_default="reserved"),
        sa.Column("steps", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reserved_usd", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("budget_day", sa.String(8), nullable=True),
        sa.Column("lease_until", TS, nullable=True),
        sa.Column("error", sa.String(200), nullable=True),
        sa.Column("created_at", TS, nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.UniqueConstraint("sha256", name="uq_paid_read_jobs_sha256"),
    )

    op.create_table(
        "paid_read_budget",
        sa.Column("day", sa.String(8), primary_key=True),
        sa.Column("cap_usd", sa.Numeric(10, 4), nullable=False),
        sa.Column("reserved_usd", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("spent_usd", sa.Numeric(10, 4), nullable=False, server_default="0"),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.text("now()")),
    )


def downgrade():
    op.drop_table("paid_read_budget")
    op.drop_table("paid_read_jobs")
    op.drop_index("ix_record_revisions_entity", table_name="record_revisions")
    op.drop_table("record_revisions")
    op.drop_index("ix_customer_quotes_owner", table_name="customer_quotes")
    op.drop_table("customer_quotes")
    op.drop_table("video_match_candidates")
    op.drop_table("video_sightings")
    op.drop_index("ix_video_evidence_video", table_name="video_evidence")
    op.drop_table("video_evidence")
    op.drop_index("ix_video_publications_video", table_name="video_publications")
    op.drop_index("ix_video_publications_url", table_name="video_publications")
    op.drop_table("video_publications")
    op.drop_index("ix_video_product_links_sku", table_name="video_product_links")
    op.drop_index("ix_video_product_links_video", table_name="video_product_links")
    op.drop_table("video_product_links")
    op.drop_index("ix_sales_campaigns_window", table_name="sales_campaigns")
    op.drop_table("sales_campaigns")
    for col in ("revision", "verified_by", "verified_at", "file_meta", "title",
                "approved_description", "status", "origin"):
        op.drop_column("video_library", col)
