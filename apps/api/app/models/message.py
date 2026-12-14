import uuid
from datetime import datetime, timezone
from sqlalchemy import String, Text, BigInteger, ForeignKey, Enum as PgEnum, DateTime, Index
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.models import Base
import enum

class MsgDirection(str, enum.Enum):
    inbound  = "inbound"
    outbound = "outbound"

class MsgSender(str, enum.Enum):
    user         = "user"
    ai           = "ai"
    human_agent  = "human_agent"

def _external_id_from_wa_id(context):
    """Default external_id to wa_id so existing `Message(wa_id=…)` (WhatsApp)
    keeps working after the channel cutover; Messenger/IG messages pass it."""
    return context.get_current_parameters().get("wa_id")


def _utcnow() -> datetime:
    """Timezone-AWARE. A naive utcnow() written to a timestamptz column is read
    by Postgres in the session's own zone: under Africa/Nairobi every message
    was stored three hours early (second review, 2026-11-30), which broke
    anything that compares a message's time with a real instant."""
    return datetime.now(timezone.utc)


class Message(Base):
    __tablename__ = "messages"

    # Postgres does NOT index a foreign key automatically, and this is the
    # dashboard's hottest access path: every inbox load groups the latest
    # message / last outbound / unread count by conversation_id, and opening a
    # chat reads one thread ordered by created_at. Without this every one of
    # those was a sequential scan of the WHOLE messages table, so the UI got
    # linearly slower as the business talked to more customers (2026-08-13).
    # Composite (not just conversation_id): the second column serves the
    # ORDER BY / MAX(created_at) from the index itself, no sort step.
    __table_args__ = (
        Index("ix_messages_conversation_id_created_at", "conversation_id", "created_at"),
    )

    id              : Mapped[uuid.UUID]        = mapped_column(primary_key=True, default=uuid.uuid4)
    name            : Mapped[str | None]       = mapped_column(String(100), nullable=True)
    # WhatsApp handle — populated for WhatsApp (shim); NULL for Messenger/IG.
    wa_id           : Mapped[str | None]       = mapped_column(String(30), nullable=True, index=True)
    channel         : Mapped[str]              = mapped_column(String(20), nullable=False, server_default="whatsapp")
    # Channel-native handle (wa_id | PSID | IGSID) == the conversation's external_id.
    external_id     : Mapped[str | None]       = mapped_column(String(131), nullable=True, index=True, default=_external_id_from_wa_id)
    person_id       : Mapped[uuid.UUID | None] = mapped_column(ForeignKey("persons.id", ondelete="SET NULL"), nullable=True, index=True)
    conversation_id : Mapped[uuid.UUID | None] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), nullable=True)
    direction       : Mapped[MsgDirection]     = mapped_column(PgEnum(MsgDirection), nullable=False)
    sender          : Mapped[MsgSender]        = mapped_column(PgEnum(MsgSender), default=MsgSender.user)
    text            : Mapped[str | None]       = mapped_column(Text, nullable=True)
    waba_msg_id     : Mapped[str | None]       = mapped_column(String(100), nullable=True)
    agent_id        : Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    ts_ms           : Mapped[int | None]       = mapped_column(BigInteger, nullable=True)
    media_id        : Mapped[str | None]       = mapped_column(String(200), nullable=True)
    media_type      : Mapped[str | None]       = mapped_column(String(20), nullable=True)
    media_url       : Mapped[str | None]       = mapped_column(Text, nullable=True)
    media_caption   : Mapped[str | None]       = mapped_column(Text,        nullable=True)
    mime_type       : Mapped[str | None]       = mapped_column(String(100), nullable=True)
    filename       : Mapped[str | None]        = mapped_column(String(200), nullable=True)
    # For Facebook/Instagram comment messages: the source-post context so an
    # agent (and the AI) can see WHAT the comment is replying to. Shape:
    #   {"post_id", "title", "permalink", "thumb"} — any field may be missing.
    # NULL for every non-comment message. Kept as one JSONB blob so new context
    # fields (ad id, parent comment, …) never need another migration.
    comment_context : Mapped[dict | None]      = mapped_column(JSONB, nullable=True)
    # Reply-to (quote): when this message is a reply to an earlier one, the source
    # message id + a cached snippet of its text + who sent it, so the thread renders
    # the quoted bubble without a join. On WhatsApp the reply is also delivered
    # natively (Cloud API context.message_id, resolved from the source's waba_msg_id).
    reply_to_id     : Mapped[uuid.UUID | None] = mapped_column(ForeignKey("messages.id", ondelete="SET NULL"), nullable=True)
    reply_to_text   : Mapped[str | None]       = mapped_column(Text, nullable=True)
    reply_to_sender : Mapped[str | None]       = mapped_column(String(20), nullable=True)
    # Team-facing English rendering of a foreign-language message (either
    # direction — customers write Bulgarian/French/…, and Neema mirrors their
    # language back). Filled lazily by services/translate.py when a human opens
    # the thread, then cached here forever. Dashboard-only: the agent's own
    # history builder and every send path read `text`, never this. When the
    # original is already readable (English/Swahili) this stores a copy of
    # `text` as the "nothing to do" marker, so it is never re-checked.
    translated_text : Mapped[str | None]       = mapped_column(Text, nullable=True)
    translated_from : Mapped[str | None]       = mapped_column(String(24), nullable=True)
    # What a non-plain inbound message IS, for the team (services/inbound_kinds.py):
    #   {"v", "type" (Meta's own), "kind" (location | contacts | reaction | sticker |
    #    reply | form | order | system | welcome | call_permission | voicemail |
    #    deleted | edited | unsupported | plain), …render fields…,
    #    "errors": [{code, title, details}],          # whenever Meta sent any
    #    "payload": {…redacted structure…}}           # unhandled types only
    # NULL for plain text / media. Team-only: the thread endpoint drops
    # `payload`; the agent's history and every send path read `text`, never this.
    raw_meta        : Mapped[dict | None]      = mapped_column(JSONB, nullable=True)
    # A voice note's transcription outcome (services/voice_notes.py). The
    # verbatim words live in `text` (what the thread, the agent's history and
    # previews already read); this says what happened — none | queued | done |
    # silent | failed:<reason> — and transcript_lang the spoken language
    # (ISO-639-1). NULL on every non-audio message.
    transcript_status: Mapped[str | None]      = mapped_column(String(40), nullable=True)
    transcript_lang : Mapped[str | None]       = mapped_column(String(12), nullable=True)
    created_at      : Mapped[datetime]         = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)

    conversation = relationship("Conversation", back_populates="messages")