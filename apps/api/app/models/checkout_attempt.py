import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Index, Integer, Numeric, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CheckoutAttempt(Base):
    """One confirmed checkout, and the ONE request id the hub is asked with.

    The row is committed BEFORE the hub is called, so a timeout, a second
    submission or a restart all find the same `client_request_id` and send it
    again — the hub answers with the order it already made
    (services/checkout). `state`:

        pending     saved, not yet answered (or answered and not yet recorded)
        placed      the hub's order is recorded here; `result` is what the
                    customer was (or is to be) told
        refused     the hub said no — nothing exists there
        superseded  never answered, and the customer changed the cart: staff
                    are told to look for it in the hub
    """
    __tablename__ = "checkout_attempts"
    __table_args__ = (
        # one open attempt per customer thread: two submissions cannot both start one
        Index("uq_checkout_attempts_open", "channel", "store_key", unique=True,
              postgresql_where=text("state = 'pending'")),
        Index("ix_checkout_attempts_thread", "channel", "store_key", "created_at"),
    )

    id                : Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    client_request_id : Mapped[str] = mapped_column(String(64), unique=True)
    channel           : Mapped[str] = mapped_column(String(20), default="whatsapp")
    store_key         : Mapped[str] = mapped_column(String(80))       # the thread's handle (wa_id / PSID)
    person_id         : Mapped[uuid.UUID | None] = mapped_column(ForeignKey("persons.id", ondelete="SET NULL"), nullable=True)
    buyer_phone       : Mapped[str | None] = mapped_column(String(30), nullable=True)
    fingerprint       : Mapped[str] = mapped_column(String(40))
    state             : Mapped[str] = mapped_column(String(16), default="pending")
    accepted_total    : Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    accepted_currency : Mapped[str | None] = mapped_column(String(3), nullable=True)
    delivery          : Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    request           : Mapped[dict | None] = mapped_column(JSONB, nullable=True)   # what was asked (no secrets)
    result            : Mapped[dict | None] = mapped_column(JSONB, nullable=True)   # what the tool answered
    hub_order_id      : Mapped[int | None] = mapped_column(Integer, nullable=True)
    hub_order_number  : Mapped[str | None] = mapped_column(String(40), nullable=True)
    review            : Mapped[dict | None] = mapped_column(JSONB, nullable=True)   # the hub's figure differs
    tries             : Mapped[int] = mapped_column(Integer, default=0)
    last_error        : Mapped[str | None] = mapped_column(Text, nullable=True)
    lease_until       : Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at        : Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at        : Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    completed_at      : Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
