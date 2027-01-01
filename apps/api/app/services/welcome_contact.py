"""One-time contact cards after Neema's accepted welcome."""

import hashlib
import logging

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.core.phone import whatsapp_ids
from app.core.whatsapp_recipient import recipient_phone
from app.models.app_setting import AppSetting
from app.models.message import Message, MsgDirection

_log = logging.getLogger(__name__)
_NAME = "Bethany House"
_CONTACT_META_KEY = "welcome_contact"
_SAVE_NOTE = {
    "en": "Save our contact for product questions or order updates. Call, WhatsApp or text us on either number.",
    "sw": "Hifadhi mawasiliano yetu kwa maswali au taarifa za agizo lako. Tupigie, tutumie WhatsApp au SMS kwa namba yoyote kati ya hizi.",
    "fr": "Enregistrez notre contact pour vos questions ou le suivi de votre commande. Vous pouvez appeler ou nous écrire par WhatsApp ou SMS sur les deux numéros.",
    "pt": "Guarde o nosso contacto para dúvidas sobre produtos ou para acompanhar a sua encomenda. Pode ligar ou escrever por WhatsApp ou SMS para qualquer um dos números.",
    "ar": "احفظ بيانات الاتصال بنا للاستفسار عن المنتجات أو متابعة طلبك. يمكنك الاتصال بنا أو مراسلتنا عبر واتساب أو الرسائل النصية على أيٍّ من الرقمين.",
    "hi": "उत्पादों से जुड़े सवालों और ऑर्डर की जानकारी के लिए हमारा संपर्क नंबर सहेज लें। आप किसी भी नंबर पर कॉल, व्हाट्सऐप या एसएमएस कर सकते हैं।",
    "am": "ስለ ምርቶቻችን መጠየቅ ወይም የትዕዛዝዎን ሁኔታ ለመከታተል የመገናኛ ቁጥራችንን ያስቀምጡ። በሁለቱም ቁጥሮች በስልክ፣ በዋትስአፕ ወይም በኤስኤምኤስ ሊያገኙን ይችላሉ።",
    "es": "Guarde nuestro contacto para consultar productos o recibir información de su pedido. Puede llamarnos o escribirnos por WhatsApp o SMS a cualquiera de los dos números.",
    "vi": "Vui lòng lưu thông tin liên hệ của chúng tôi để hỏi về sản phẩm hoặc theo dõi đơn hàng. Bạn có thể gọi, nhắn WhatsApp hoặc SMS đến một trong hai số.",
    "tl": "I-save ang aming contact para sa mga tanong tungkol sa produkto o update sa order. Maaari kayong tumawag, mag-WhatsApp o mag-text sa alinman sa dalawang numero.",
}


def save_note(preferred: str | None, inbound_text: str) -> str | None:
    """Use a saved preference before lexical inference; a card needs no English filler."""
    from app.services import customer_state
    if preferred:
        code = preferred.strip().lower().replace("_", "-").split("-", 1)[0]
        return _SAVE_NOTE.get("tl" if code == "fil" else code)
    guessed = customer_state.guess_language(inbound_text)
    return _SAVE_NOTE.get(guessed or "en")


async def _preferred_language(db, channel: str, recipient: str) -> str | None:
    from app.models.conversation import Conversation
    from app.models.person import Person
    from app.services import customer_state
    match = Conversation.external_id == recipient
    if channel == "whatsapp":
        handles = whatsapp_ids(recipient_phone(recipient) or recipient)
        handles += [f"+{handle}" for handle in handles]
        match = or_(match, Conversation.external_id.in_(handles), Conversation.wa_id.in_(handles))
    person = await db.scalar(select(Person).join(Conversation, Conversation.person_id == Person.id)
                             .where(Conversation.channel == channel, match).limit(1))
    return customer_state.language_of(person)


def not_contact_followup():
    """The follow-up belongs in chat history but never answers a new enquiry."""
    return Message.raw_meta[_CONTACT_META_KEY].astext.is_distinct_from("true")


async def reserve(db, channel: str, recipient: str) -> bool:
    """Reserve one attempt before sending, independently of chat history and Redis."""
    identity = recipient_phone(recipient) if channel == "whatsapp" else recipient
    if not identity or channel not in ("whatsapp", "messenger"):
        return False
    match = Message.external_id == recipient
    if channel == "whatsapp":
        handles = whatsapp_ids(identity)
        handles += [f"+{handle}" for handle in handles]
        match = or_(Message.wa_id.in_(handles), Message.external_id.in_(handles))

    # Photos sent while composing the first reply aren't themselves a welcome.
    previous = await db.scalar(select(Message.id).where(
        Message.channel == channel, Message.direction == MsgDirection.outbound, match,
        or_(Message.media_type.is_(None), Message.media_type == "text"),
    ).limit(1))
    if previous is not None:
        return False
    # The atomic insert also covers concurrent turns and survives clearing a chat.
    key = "welcome_card:" + hashlib.sha256(f"{channel}:{identity}".encode()).hexdigest()
    claim = insert(AppSetting).values(id=key, value="reserved").on_conflict_do_nothing()
    return await db.scalar(claim.returning(AppSetting.id)) is not None


async def deliver(redis, channel: str, recipient: str, numbers: tuple[str, ...],
                  inbound_text: str, *, page_id: str | None = None) -> None:
    """Send the save note and card in order. Never replay ambiguous delivery."""
    from app.database import AsyncSessionLocal
    from app.services import messaging, meta_send

    async def save(text, provider_id=None, meta=None):
        meta = {**(meta or {}), _CONTACT_META_KEY: True}
        async with AsyncSessionLocal() as db:
            if channel == "whatsapp":
                await messaging.save_outbound_message(db, redis, recipient, text,
                                                     waba_msg_id=provider_id, raw_meta=meta)
            else:
                await messaging.save_outbound_channel_message(db, redis, channel, recipient, text,
                                                             provider_reply_id=provider_id, raw_meta=meta,
                                                             page_id=page_id)

    if channel == "messenger" and page_id is None:
        try:
            page_id = await meta_send.page_of_contact(channel, recipient)
        except Exception as exc:
            _log.warning("Messenger welcome card could not resolve its Page (%s)", type(exc).__name__)
            return

    try:
        async with AsyncSessionLocal() as db:
            preferred = await _preferred_language(db, channel, recipient)
        note = save_note(preferred, inbound_text)
        if note:
            try:
                provider_id = await meta_send.send_to_channel(channel, recipient, note, page_id=page_id)
                await save(note, provider_id)
            except messaging.SendOutcomeUnknown:
                await save(note, meta={"delivery": {"status": "unknown"}})
    except Exception as exc:
        _log.warning("%s contact save note failed (%s)", channel, type(exc).__name__)

    meta = {"v": 1, "type": "contacts", "kind": "contacts",
            "contacts": [{"name": _NAME, "phones": list(numbers)}]}
    try:
        try:
            if channel == "whatsapp":
                card = {"name": {"formatted_name": _NAME, "first_name": _NAME},
                        "phones": [{"phone": number, "type": "WORK"} for number in numbers]}
                provider_id = await messaging.send_whatsapp_contact(recipient, card)
            else:
                provider_id = await meta_send.send_meta_carousel(recipient, [{
                    "title": _NAME, "subtitle": " · ".join(numbers),
                    "buttons": [{"type": "phone_number", "title": number, "payload": number}
                                for number in numbers],
                }], page_id=page_id)
                if not provider_id:
                    raise messaging.SendOutcomeUnknown("Messenger contacts response omitted the message ID")
        except messaging.SendOutcomeUnknown:
            provider_id = None
            meta["delivery"] = {"status": "unknown"}
            _log.warning("%s welcome contact card delivery is unknown", channel)
        await save(f"Shared contact: {_NAME} ({', '.join(numbers)})", provider_id, meta)
    except Exception as exc:
        _log.warning("%s welcome contact card failed (%s)", channel, type(exc).__name__)
