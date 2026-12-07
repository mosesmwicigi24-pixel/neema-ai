"""MoneyGram and Western Union: the owner's own instructions, sent by code
(owner, 2026-12-07).

Until now a customer abroad who chose Western Union or MoneyGram was told a
colleague would send the receiving details, and then waited. The owner wrote
the instructions to give them. They go out:

  * when the customer's message CHOOSES MoneyGram or Western Union ("I'll pay
    by Western Union", "can I send it through MoneyGram?") and not when it
    rules it out ("I don't have Western Union");
  * only once an ORDER is placed (the order number is in the message), the
    order is not in KES (Kenyans pay by M-Pesa) and not paid, and it is
    recent;
  * once per order, as its own message right after Neema's reply, word for
    word (the model never retypes recipient details);
  * on WhatsApp and in Messenger / Instagram DMs only, never on a public
    comment.

The team is told in the thread when the details went out, and again when the
customer then sends a reference number (an MTCN or a MoneyGram reference), so
a person confirms receipt in the Hub. Neema never says the money arrived.
Mukuru and bank transfers are unchanged: a colleague gives those details.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone

from app.core.config import settings

_log = logging.getLogger("neema.transfer_details")

DEFAULT_TEXT = (
    "Kindly pay for your Bethany House order via MoneyGram or Western Union. Select Kenya "
    "as the destination and choose **Mobile Wallet → M‑PESA** where available. You can also "
    "choose **Cash Pickup**.\n\n"
    "**Recipient:** Moses Mwicigi Nganga  \n"
    "**Location:** Nairobi, Kenya  \n"
    "**M‑PESA / Phone:** +254 727 891 989\n\n"
    "Once you’ve paid, please message us privately with your order number and your "
    "MoneyGram reference number or Western Union MTCN so we can confirm receipt.\n\n"
    "Thank you for choosing Bethany House!")

CHANNELS = ("whatsapp", "messenger", "instagram")
ORDER_DAYS = 14
_PAID = {"paid", "completed", "settled", "success", "succeeded"}

_RAIL = re.compile(r"\b(western\s*union|money\s*gram)\b", re.I)
# "I don't have Western Union", "not MoneyGram", "sina Western Union": ruled out.
_NOT = re.compile(r"\b(?:don'?t|do not|doesn'?t|no|not|never|without|cannot|can'?t|hakuna|sina|hatuna|"
                  r"pas de|n'ai pas|não tenho|sem)\b[\w\s']{0,24}$", re.I)
# A reference after paying: an MTCN (10 digits) or a MoneyGram reference (8).
_REF = re.compile(r"(?<!\d)(\d[\d\s-]{6,14}\d)(?!\d)")
_REF_WORDS = re.compile(r"\b(mtcn|reference|ref|tracking|control number|sent|paid|nimetuma|nimelipa|"
                        r"j'ai payé|envoyé|paguei|enviei)\b", re.I)


def chosen_rail(text: str | None) -> str | None:
    """'Western Union' / 'MoneyGram' when the message chooses or asks about it."""
    t = text or ""
    for m in _RAIL.finditer(t):
        if _NOT.search(t[max(0, m.start() - 40):m.start()]):
            continue
        return "MoneyGram" if "gram" in m.group(1).lower() else "Western Union"
    return None


def reference_in(text: str | None) -> str | None:
    """The transfer reference a customer sends after paying, or None."""
    t = text or ""
    if not _REF_WORDS.search(t):
        return None
    for m in _REF.finditer(t):
        digits = re.sub(r"\D", "", m.group(1))
        if 8 <= len(digits) <= 12:
            return digits
    return None


def compose(order_number: str | None, channel: str) -> str:
    """The owner's text, with the order number first; WhatsApp bold is one
    star, Messenger and Instagram show no markup at all."""
    text = (getattr(settings, "transfer_instructions", "") or "").strip() or DEFAULT_TEXT
    if order_number:
        text = f"Your Bethany House order number is #{str(order_number).lstrip('#')}.\n\n" + text
    text = text.replace("  \n", "\n")
    if channel == "whatsapp":
        return re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    return text.replace("**", "")


async def _open_order(db, channel: str, key: str):
    """The contact's newest recent unpaid order that is not in KES, or None."""
    from sqlalchemy import or_, select
    from app.models.conversation import Conversation
    from app.models.order_event import OrderEvent
    conv = (await db.execute(select(Conversation).where(
        Conversation.channel == channel,
        or_(Conversation.wa_id == key, Conversation.external_id == key)))).scalars().first()
    conds = [OrderEvent.wa_id == key]
    if conv is not None and conv.person_id is not None:
        conds.append(OrderEvent.person_id == conv.person_id)
    since = datetime.now(timezone.utc) - timedelta(days=ORDER_DAYS)
    rows = (await db.execute(select(OrderEvent).where(
        or_(*conds), OrderEvent.created_at >= since, OrderEvent.hub_order_number.isnot(None))
        .order_by(OrderEvent.created_at.desc()).limit(5))).scalars().all()
    for o in rows:
        ccy = str(o.hub_currency or o.currency or "KES").upper()
        paid = str(o.hub_payment_status or o.payment_status or "").lower() in _PAID
        if ccy != "KES" and not paid:
            return conv, o
    return conv, None


async def _team_note(db, redis, conv, text: str, title: str) -> None:
    from app.models.message import Message, MsgDirection, MsgSender
    if conv is None:
        return
    db.add(Message(channel=conv.channel, wa_id=conv.wa_id, external_id=conv.external_id,
                   person_id=conv.person_id, conversation_id=conv.id,
                   direction=MsgDirection.outbound, sender=MsgSender.human_agent,
                   text=text, media_type="note"))
    await db.commit()
    if redis is not None:
        try:
            await redis.publish("ws:channel:agents:all", json.dumps({
                "event": "notification", "type": "transfer_details", "title": title,
                "body": text[:300], "conv_id": str(conv.id)}))
        except Exception:
            pass


async def after_reply(db, redis, channel: str, key: str, inbound_text: str, *, send, save) -> str | None:
    """Run after Neema's reply went out. `send(text)` delivers a message on
    this thread and returns its provider id; `save(text, provider_id)` records
    it. Returns "sent", "reference" or None. Never raises."""
    if channel not in CHANNELS or not getattr(settings, "transfer_details_enabled", True):
        return None
    try:
        rail = chosen_rail(inbound_text)
        ref = reference_in(inbound_text)
        if not rail and not ref:
            return None
        conv, order = await _open_order(db, channel, key)
        if order is None:
            return None
        number = order.hub_order_number
        sent_key = f"xfer:sent:{order.id}"
        if rail:
            if redis is not None and not await redis.set(sent_key, rail, nx=True, ex=ORDER_DAYS * 86400):
                rail = None                              # already sent for this order
            if rail:
                text = compose(number, channel)
                try:
                    provider_id = await send(text)
                except Exception:
                    if redis is not None:
                        await redis.delete(sent_key)   # not sent: the next choice tries again
                    raise
                await save(text, provider_id)
                await _team_note(db, redis, conv,
                                 f"💸 {rail} payment details sent for order #{number} (the owner's "
                                 "MoneyGram / Western Union instructions). Confirm receipt in the Hub "
                                 "when the customer sends their reference.",
                                 f"💸 {rail} details sent — #{number}")
                _log.info("transfer details sent on %s for order %s (%s)", channel, number, rail)
                return "sent"
        if ref and redis is not None and await redis.get(sent_key):
            if await redis.set(f"xfer:ref:{order.id}:{ref}", "1", nx=True, ex=ORDER_DAYS * 86400):
                await _team_note(db, redis, conv,
                                 f"💸 The customer sent a transfer reference for order #{number}: {ref}. "
                                 "Check it with MoneyGram / Western Union and confirm receipt in the Hub "
                                 "— Neema has NOT told them the money arrived.",
                                 f"💸 Transfer reference — #{number}")
                return "reference"
    except Exception as exc:
        _log.warning("transfer details step failed on %s: %s", channel, exc)
    return None
