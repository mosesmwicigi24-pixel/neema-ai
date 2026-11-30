from datetime import datetime, timezone

from sqlalchemy import DateTime, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class HubEventRecord(Base):
    """One lifecycle event the hub (or the M-Pesa reconciler) reported, kept
    until everything it calls for has been done (services/hub_inbox).

    The row is committed before the webhook answers, so the hub's "delivered"
    means "Neema has it on disk". Three things are tracked apart, because
    they fail apart:

        state    received → done | failed        is there work left on it?
        effect   what it did to the ORDER and its deal (applied / stale /
                 ambiguous / no_order / none) — done once
        notify   what the CUSTOMER was told (pending / sent / unknown /
                 human / none / failed) — retried on its own
    """
    __tablename__ = "hub_event_inbox"
    __table_args__ = (
        Index("ix_hub_event_inbox_due", "state", "next_attempt_at"),
        Index("ix_hub_event_inbox_order", "hub_order_id"),
        Index("ix_hub_event_inbox_number", "order_number"),
    )

    id              : Mapped[str] = mapped_column(String(160), primary_key=True)
    type            : Mapped[str] = mapped_column(String(60), default="")
    payload         : Mapped[dict] = mapped_column(JSONB, default=dict)
    hub_order_id    : Mapped[int | None] = mapped_column(Integer, nullable=True)
    order_number    : Mapped[str | None] = mapped_column(String(40), nullable=True)
    occurred_at     : Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received_at     : Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    state           : Mapped[str] = mapped_column(String(16), default="received")
    effect          : Mapped[str | None] = mapped_column(String(24), nullable=True)
    effect_detail   : Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    notify          : Mapped[str] = mapped_column(String(16), default="pending")
    notify_detail   : Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    attempts        : Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at : Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until     : Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error      : Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at      : Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
