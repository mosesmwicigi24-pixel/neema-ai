"""Durable website enquiry and its one-way WhatsApp handoff."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class WebHandoff(Base):
    __tablename__ = "web_handoffs"
    __table_args__ = (
        UniqueConstraint("short_proof_digest", name="uq_web_handoffs_short_proof_digest"),
        Index("ix_web_handoffs_sender", "verified_wa_id", "verified_at"),
        Index("ix_web_handoffs_hub_due", "hub_due_at"),
        Index("ix_web_handoffs_source", "source_id", "created_at"),
        Index("uq_web_handoffs_pending_source", "source_id", unique=True,
              postgresql_where=text("verified_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"),
    )
    reference: Mapped[str] = mapped_column(String(24), unique=True)
    expected_phone: Mapped[str] = mapped_column(String(16))
    enquiry: Mapped[str] = mapped_column(Text)
    cart_code: Mapped[str | None] = mapped_column(String(11))
    nonce: Mapped[uuid.UUID | None]
    short_proof_digest: Mapped[str | None] = mapped_column(String(64))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_wa_id: Mapped[str | None] = mapped_column(String(30))
    verified_message_id: Mapped[str | None] = mapped_column(String(200))
    hub_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hub_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    hub_lead_id: Mapped[int | None]
    hub_customer_id: Mapped[int | None]
    hub_identity_status: Mapped[str | None] = mapped_column(String(16))
