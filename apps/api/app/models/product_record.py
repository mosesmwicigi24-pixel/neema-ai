"""Durable product and campaign records (owner, 2026-12-14).

A reel Bethany House publishes is registered ONCE by a member of staff: the
exact Hub product variant it shows, and an approved description of what the
video shows (kept apart from what comes with the product). From then on a
customer who shares that reel, its link, its VID reference or a copy of the
file is answered from these rows — no model identifies the product again.

What a reel says about price is HISTORY. Today's price, stock, payment methods
and delivery come from the Hub and the approved business settings; an offer
comes from an approved campaign whose window is open now; a price already
quoted to a customer comes from their confirmed quote.

Every table here is additive. A record leaves Neema's answers by `status`
("retired"), and private media leaves the database by being cleared
("removed"); the audit trail (`record_revisions`) keeps who changed what.
"""

import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import (DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
                        UniqueConstraint, text)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base
from app.models.checkout_attempt import CheckoutAttempt


class VideoProductLink(Base):
    """One Hub product variant a video shows. A reel can show several (each
    with an optional moment), and many videos can show the same variant."""
    __tablename__ = "video_product_links"
    __table_args__ = (
        Index("ix_video_product_links_video", "video_id"),
        Index("ix_video_product_links_sku", "variant_sku"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    hub_product_id: Mapped[str | None] = mapped_column(String(64))
    product_slug: Mapped[str | None] = mapped_column(String(200))
    product_name: Mapped[str] = mapped_column(String(300))
    # The exact variant (size/colour/finish) — the SKU is what prices it.
    variant_id: Mapped[str | None] = mapped_column(String(64))
    variant_sku: Mapped[str | None] = mapped_column(String(120))
    variant_label: Mapped[str | None] = mapped_column(String(200))
    # What comes WITH the product (staff's words, prefilled from the Hub) —
    # never inferred from what happens to be in the shot.
    includes: Mapped[str | None] = mapped_column(Text)
    start_s: Mapped[float | None] = mapped_column(Float)
    end_s: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[str | None] = mapped_column(String(120))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VideoPublication(Base):
    """One time a video was published: a platform, a page, a post. The same
    file can be published many times, each under its own campaign."""
    __tablename__ = "video_publications"
    __table_args__ = (
        UniqueConstraint("platform", "post_id", name="uq_video_publications_post"),
        Index("ix_video_publications_url", "url_key"),
        Index("ix_video_publications_video", "video_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    platform: Mapped[str] = mapped_column(String(20))          # facebook | instagram | tiktok | whatsapp …
    account: Mapped[str | None] = mapped_column(String(200))   # the page or account
    post_id: Mapped[str | None] = mapped_column(String(120))
    url: Mapped[str | None] = mapped_column(Text)
    # The URL reduced to what identifies the post (services/product_records.url_key).
    url_key: Mapped[str | None] = mapped_column(String(300))
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The caption as published: evidence of what was SAID then, never today's terms.
    caption: Mapped[str | None] = mapped_column(Text)
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sales_campaigns.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VideoEvidence(Base):
    """A timestamped piece of what a video carries, kept by KIND: publishing
    metadata, text seen on screen, speech. A customer's own footage is scoped
    to their conversation (`owner`)."""
    __tablename__ = "video_evidence"
    __table_args__ = (Index("ix_video_evidence_video", "video_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))              # metadata | onscreen_text | speech | visual
    t_start: Mapped[float | None] = mapped_column(Float)
    t_end: Mapped[float | None] = mapped_column(Float)
    text: Mapped[str] = mapped_column(Text)
    scope: Mapped[str] = mapped_column(String(14), default="publisher", server_default="publisher")
    owner: Mapped[str | None] = mapped_column(String(160))     # "<channel>:<key>" for a conversation's footage
    source: Mapped[str | None] = mapped_column(String(40))     # staff | caption | transcribe | …
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VideoSighting(Base):
    """A conversation that has sent this video: what lets a customer's own
    VID reference resolve for them and nobody else."""
    __tablename__ = "video_sightings"
    __table_args__ = (UniqueConstraint("video_id", "owner", name="uq_video_sightings_owner"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    owner: Mapped[str] = mapped_column(String(160))
    message_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class VideoMatchCandidate(Base):
    """A clip that LOOKS (or sounds) like a video on record. A candidate is
    for a person to review; it never establishes a product variant by itself."""
    __tablename__ = "video_match_candidates"
    __table_args__ = (UniqueConstraint("video_id", "candidate_id", "method",
                                       name="uq_video_match_candidates"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    candidate_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("video_library.id", ondelete="CASCADE"))
    method: Mapped[str] = mapped_column(String(12))            # look | audio
    detail: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
    reviewed_by: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SalesCampaign(Base):
    """An approved offer with a real window (start and end, with a timezone),
    the products or variants it covers, where it applies, and how it behaves
    beside another offer."""
    __tablename__ = "sales_campaigns"
    __table_args__ = (Index("ix_sales_campaigns_window", "status", "starts_at", "ends_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(40), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    # {"percent": 10} and/or {"free_delivery": true}, plus "terms" in words.
    offer: Mapped[dict] = mapped_column(JSONB, default=dict)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    timezone: Mapped[str] = mapped_column(String(64), default="Africa/Nairobi",
                                          server_default="Africa/Nairobi")
    scope: Mapped[str] = mapped_column(String(12), default="variants", server_default="variants")
    skus: Mapped[list] = mapped_column(JSONB, default=list)          # product SKUs (scope products)
    variant_skus: Mapped[list] = mapped_column(JSONB, default=list)  # exact variants (scope variants)
    categories: Mapped[list] = mapped_column(JSONB, default=list)
    markets: Mapped[list] = mapped_column(JSONB, default=list)       # [] = every market; else ["KE", "ZM", …]
    channels: Mapped[list] = mapped_column(JSONB, default=list)      # [] = every channel
    priority: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # exclusive: when it applies, no other offer does. best: the customer
    # gets the single best eligible offer. Offers never stack.
    stacking: Mapped[str] = mapped_column(String(12), default="best", server_default="best")
    status: Mapped[str] = mapped_column(String(12), default="draft", server_default="draft")
    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    approved_by: Mapped[str | None] = mapped_column(String(120))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CustomerQuote(Base):
    """A price Bethany House has confirmed to one customer, exactly as issued.
    It survives the campaign ending and the catalogue price changing: what was
    promised is kept (the business's own policy on commitments decides the rest)."""
    __tablename__ = "customer_quotes"
    __table_args__ = (Index("ix_customer_quotes_owner", "owner", "issued_at"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner: Mapped[str] = mapped_column(String(160))            # "<channel>:<key>"
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"))
    product_name: Mapped[str] = mapped_column(String(300))
    hub_product_id: Mapped[str | None] = mapped_column(String(64))
    variant_sku: Mapped[str | None] = mapped_column(String(120))
    variant_label: Mapped[str | None] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    currency: Mapped[str] = mapped_column(String(3))
    included: Mapped[str | None] = mapped_column(Text)
    shipping_terms: Mapped[str | None] = mapped_column(Text)
    # Only a validity that was actually STATED to the customer; None otherwise.
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    campaign_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("sales_campaigns.id", ondelete="SET NULL"))
    video_code: Mapped[str | None] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(20), default="neema", server_default="neema")
    message_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12), default="confirmed", server_default="confirmed")
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[str | None] = mapped_column(String(120))


class CheckoutQuoteLink(Base):
    """Attribution for accepted quote lines on an existing Hub checkout."""
    __tablename__ = "checkout_quote_links"
    __table_args__ = (Index("ix_checkout_quote_links_quote_id", "quote_id"),)

    checkout_attempt_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(CheckoutAttempt.__table__.c.id, ondelete="CASCADE"), primary_key=True)
    quote_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("customer_quotes.id", ondelete="RESTRICT"), primary_key=True)
    acceptance_message_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("messages.id", ondelete="SET NULL"))
    linked_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"))
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    linked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class RecordRevision(Base):
    """Who approved or corrected what, and when: one row per change."""
    __tablename__ = "record_revisions"
    __table_args__ = (Index("ix_record_revisions_entity", "entity", "entity_id", "revision"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    entity: Mapped[str] = mapped_column(String(20))      # video | link | publication | campaign | quote
    entity_id: Mapped[uuid.UUID] = mapped_column()
    revision: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(30))
    actor: Mapped[str | None] = mapped_column(String(120))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)


class PaidReadJob(Base):
    """The one paid read of an unknown video, reserved BEFORE a provider is
    called. Concurrent forwards of the same file share it; completed steps are
    kept so a retry resumes; a step whose outcome is unknown is reconciled
    before anything is paid for again."""
    __tablename__ = "paid_read_jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    # reserved | running | uncertain | done | failed | deferred
    status: Mapped[str] = mapped_column(String(12), default="reserved", server_default="reserved")
    steps: Mapped[dict] = mapped_column(JSONB, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=0, server_default="0")
    budget_day: Mapped[str | None] = mapped_column(String(8))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaidReadBudget(Base):
    """A day's paid-read money, reserved before it is spent (one row per UTC
    day). A reservation is one conditional UPDATE: it can never overshoot."""
    __tablename__ = "paid_read_budget"

    day: Mapped[str] = mapped_column(String(8), primary_key=True)     # YYYYMMDD, UTC
    cap_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4))
    reserved_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=0, server_default="0")
    spent_usd: Mapped[Decimal] = mapped_column(Numeric(10, 4), default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),
                                                 server_default=text("now()"))


__all__ = ["VideoProductLink", "VideoPublication", "VideoEvidence", "VideoSighting",
           "VideoMatchCandidate", "SalesCampaign", "CustomerQuote", "RecordRevision",
           "PaidReadJob", "PaidReadBudget"]
