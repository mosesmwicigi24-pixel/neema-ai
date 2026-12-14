"""One video Neema has read, kept for good (owner, 2026-12-14).

A clip posted on social media is sent to us again for years. What Neema learnt
from it the first time (its stills, the words in it, what it shows) is saved
here under an ID of its own, so the same video is never paid for twice.
"""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Index, Integer, LargeBinary, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class VideoRecord(Base):
    __tablename__ = "video_library"
    __table_args__ = (
        Index("ix_video_library_look", "frames", "duration_s"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    # The ID people and Neema use: "VID-" and 10 characters from the file's hash.
    code: Mapped[str] = mapped_column(String(16), unique=True)
    # The exact file. A copy re-saved by an app has another hash: it gets a row
    # of its own pointing at the original through `same_as`.
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    same_as: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("video_library.id", ondelete="SET NULL"))
    # What it LOOKS like (services/video_library.fingerprint): matches a
    # re-encoded copy of the same clip.
    fingerprint: Mapped[str | None] = mapped_column(String(1024))
    duration_s: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    frames: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    has_audio: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # The stills, kept in the row as well as on disk: the media folder can be
    # cleaned, the record cannot lose its picture.
    sheet_name: Mapped[str | None] = mapped_column(String(80))
    sheet_jpeg: Mapped[bytes | None] = mapped_column(LargeBinary)
    speech: Mapped[str | None] = mapped_column(Text)
    lang: Mapped[str | None] = mapped_column(String(8))
    # What the video shows, written once.
    description: Mapped[str | None] = mapped_column(Text)
    described_by: Mapped[str | None] = mapped_column(String(60))
    first_channel: Mapped[str | None] = mapped_column(String(20))
    times_seen: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # ── Publisher records (services/product_records; owner, 2026-12-14) ──────
    # "customer": first seen in a conversation. "publisher": registered by
    # staff as one of Bethany House's own reels.
    origin: Mapped[str] = mapped_column(String(12), default="customer", server_default="customer")
    # active | retired (kept, never used in a reply) | removed (media cleared)
    status: Mapped[str] = mapped_column(String(12), default="active", server_default="active")
    # What staff approved the video SHOWS — kept apart from what comes with
    # the product (VideoProductLink.includes). Set ⇒ the record is the answer.
    approved_description: Mapped[str | None] = mapped_column(Text)
    title: Mapped[str | None] = mapped_column(String(200))
    # Publishing metadata (codec, size, resolution …), never prices.
    file_meta: Mapped[dict | None] = mapped_column(JSONB)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[str | None] = mapped_column(String(120))
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
