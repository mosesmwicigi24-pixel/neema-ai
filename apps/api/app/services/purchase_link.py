"""Link a social buyer to WhatsApp using their own Hub-confirmed checkout.

The checkout's person_id is the independent attribution. A phone search, a
payment report or a provider name alone never creates a link.
"""
from datetime import datetime, timezone
import hashlib
import logging
import uuid

from sqlalchemy import select, func, or_

from app.core.config import settings
from app.core.phone import to_e164, whatsapp_ids
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.models.person import Person, Identity, Identifier
from app.services.state_lock import lock_for_write

SOCIAL = ("facebook", "messenger", "instagram")
PAID = ("paid", "completed", "settled")
DEAD = ("cancelled", "canceled", "refunded", "void")
_log = logging.getLogger(__name__)


def checkout_phone(order):
    if not isinstance(order, OrderEvent):
        return None
    state = order.state or {}
    checkout = state.get("checkout") or {}
    if (order.channel not in SOCIAL or not order.person_id or not order.hub_order_id
            or not order.hub_order_number or order.hub_push_status != "pushed"
            or not checkout.get("client_request_id") or state.get("link_held")):
        return None
    phone = to_e164("+" + str((checkout.get("buyer") or {}).get("phone") or "").lstrip("+"))
    if phone and order.wa_id.lstrip("+") in whatsapp_ids(phone):
        return phone
    return None


def confirmed(order):
    state = order.state or {}
    mirrored = ((state.get("hub_seen") or {}).get("payment") or {}).get("v")
    payment = (order.hub_payment_status or "").lower()
    if (order.hub_status or "").lower() in DEAD or payment in DEAD:
        return False
    if mirrored and str(mirrored).lower() not in PAID:
        return False
    return payment in PAID or state.get("purchase_payment_confirmed") is True


async def _lock_key(db, key):
    if key and settings.purchase_phone_link_enabled:
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


async def lock_phone(db, phone):
    # The staff picker stores the same fingerprint, so a payment can acquire
    # the lock even before the customer's actual phone has reached the profile.
    if phone:
        await _lock_key(db, hashlib.sha256(phone.encode()).hexdigest())


async def _shared(db, person, phone):
    state = person.state or {}
    observation = (state.get("reported_contact") or {}).get("phone") or {}
    if observation.get("value"):
        return observation.get("channel") in SOCIAL and observation["value"] == phone
    claims = (await db.scalars(select(Identifier).where(
        Identifier.person_id == person.id, Identifier.type == "phone",
    ))).all()
    numbers = {claim.value for claim in claims
               if claim.source in ("messenger_capture", "instagram_capture")
               and not (claim.raw or {}).get("region_assumed")}
    return numbers == {phone}


async def _consider(db, order):
    phone = checkout_phone(order)
    if not phone or not confirmed(order):
        return
    await _link(db, order.person_id, phone, {"order": order.hub_order_number, "order_id": order.hub_order_id})


async def _link(db, person_id, phone, evidence):
    person = await lock_for_write(db, await db.get(Person, person_id))
    if not person or person.merged_into_id or (person.state or {}).get("purchase_link", {}).get("undone"):
        return
    if not await _shared(db, person, phone):
        return
    source_identities = (await db.scalars(select(Identity).where(Identity.person_id == person.id))).all()
    page_conflict = any((ident.raw_profile or {}).get("page_conflict") for ident in source_identities)
    variants = whatsapp_ids(phone)
    stated_by_staff = ((person.state or {}).get("contact_details") or {}).get("phone")
    staff_disagreement = bool(((person.state or {}).get("staff_confirmed") or {}).get("phone")
                              and stated_by_staff and to_e164(stated_by_staff) != phone)
    identities = (await db.scalars(select(Identity).where(
        Identity.channel == "whatsapp", Identity.external_id.in_(variants),
    ))).all()
    owners = {ident.person_id for ident in identities}
    if person.id in owners:
        return
    additional_verified = await db.scalar(select(Identifier.id).where(
        Identifier.person_id == person.id, Identifier.type == "phone",
        Identifier.confidence == "deterministic",
        Identifier.value.not_in([phone, *variants, *[f"+{value}" for value in variants]]),
    ).limit(1))
    # A second phone on the social profile or competing owner is an exception.
    own_wa = await db.scalar(select(Identity.id).where(
        Identity.channel == "whatsapp", Identity.person_id == person.id).limit(1))
    holders = set((await db.scalars(select(Identifier.person_id).where(
        Identifier.type == "phone", Identifier.value.in_([phone, *variants]),
    ))).all())
    competing = await db.scalar(select(Person.id).where(
        Person.id != person.id, Person.merged_into_id.is_(None),
        Person.state["reported_contact"]["phone"]["value"].astext == phone,
        Person.id.not_in(owners),
    ).limit(1))
    other = (await db.scalars(select(OrderEvent).where(
        OrderEvent.wa_id.in_([phone, *variants]), OrderEvent.person_id != person.id,
        OrderEvent.channel.in_(SOCIAL),
    ))).all()
    incompatible_order = await db.scalar(select(OrderEvent.id).where(
        OrderEvent.hub_order_id == evidence["order_id"],
        or_(OrderEvent.person_id.not_in(owners | {person.id}),
            OrderEvent.wa_id.not_in([phone, *variants])),
    ).limit(1))
    conflict = (page_conflict or staff_disagreement or incompatible_order is not None or additional_verified is not None or own_wa is not None or len(owners) > 1 or bool(holders - owners - {person.id})
                or competing is not None or any(confirmed(row) and checkout_phone(row) == phone
                                                and row.person_id not in owners for row in other))
    evidence = {"phone": phone, **evidence}
    if conflict or not identities:
        previous = (person.state or {}).get("purchase_link") or {}
        if conflict and previous.get("status") != "review":
            from app.models.conversation import Conversation
            from app.models.intercept import Intercept, InterceptAction
            conversation = await db.scalar(select(Conversation.id).where(
                Conversation.person_id == person.id, Conversation.channel.in_(SOCIAL),
            ).order_by(Conversation.created_at.desc()).limit(1))
            if conversation:
                db.add(Intercept(conversation_id=conversation, action=InterceptAction.flag,
                                 note="Purchase link needs review: conflicting contact evidence."))
        # Durable association, without creating a fictitious WhatsApp account.
        person.state = {**(person.state or {}), "purchase_link": {
            **evidence, "status": "review" if conflict else "awaiting_whatsapp",
        }}
        return
    primary = await lock_for_write(db, await db.get(Person, identities[0].person_id))
    if not primary or primary.merged_into_id:
        return
    source_pref = ((person.state or {}).get("contact_preferences") or {})
    dest_pref = dict((primary.state or {}).get("contact_preferences") or {})
    if source_pref.get("opt_out") and not dest_pref.get("opt_out"):
        # Keep the safer opt-out even if the link is later undone.
        dest_pref["opt_out"] = source_pref["opt_out"]
        primary.state = {**(primary.state or {}), "contact_preferences": dest_pref}
    from app.services.merge import merge_persons
    await merge_persons(db, primary.id, person.id, primary_wa_id=identities[0].external_id,
                        purchase={**evidence, "status": "linked"})


async def on_paid(db, order, event):
    # The legacy M-Pesa bridge reports a captured payment, with no order
    # balance. Its synthetic event does not establish full settlement.
    if (not settings.purchase_phone_link_enabled or not checkout_phone(order)
            or str(event.get("id") or "").startswith("mpesa:")):
        return
    phone = checkout_phone(order)
    await lock_phone(db, phone)
    order = await lock_for_write(db, order)
    if checkout_phone(order) != phone or (order.hub_status or "").lower() in DEAD or (
            (order.hub_payment_status or "").lower() in DEAD):
        return
    seen = ((order.state or {}).get("hub_seen") or {}).get("payment") or {}
    if seen.get("v") and str(seen["v"]).lower() not in PAID:
        return
    supplied = event.get("customer_phone")
    if supplied and to_e164("+" + str(supplied).lstrip("+")) != phone:
        return
    # This is called only after exact order matching and paid_in_full.
    order.state = {**(order.state or {}), "purchase_payment_confirmed": True}
    await _consider(db, order)


async def _staff_link(db, message):
    from app.services.payment_picker import fingerprint
    proof = (message.raw_meta or {}).get("staff_payment_link") or {}
    if (not proof.get("picker") or not proof.get("by") or not proof.get("purchase_paid")
            or proof.get("person") != str(message.person_id) or not proof.get("number")):
        return
    person = await db.get(Person, message.person_id)
    claim = ((person.state or {}).get("reported_contact") or {}).get("phone") if person else None
    phone = (claim or {}).get("value")
    if not phone or fingerprint(phone) != proof.get("phone_key"):
        return
    await lock_phone(db, phone)
    await _link(db, message.person_id, phone, {"order": proof["number"], "order_id": proof["id"],
                                             "staff_message_id": str(message.id)})


async def on_staff_link(db, message):
    if settings.purchase_phone_link_enabled:
        try:
            async with db.begin_nested():
                await _staff_link(db, message)
        except Exception:
            _log.exception("Could not reconsider the staff-linked purchase")


async def on_hub_staff_payment(db, event):
    """A staff picker link is an independent attribution even for a POS order
    that has no Neema checkout row. Require the exact id AND order number.
    """
    from app.services.hub_events import occurred_at, _older, _PAY_RANK
    from app.services.payment_picker import fingerprint
    payment = str(event.get("payment_status") or "").lower()
    if str(event.get("status") or "").lower() in DEAD:
        payment = "refunded"
    if (not settings.purchase_phone_link_enabled or not event.get("hub_order_id")
            or not event.get("order_number") or payment not in (*PAID, "partial", "partially_paid", "deposit", "refunded")):
        return
    query = select(Message).where(
        Message.channel.in_(SOCIAL), Message.direction == "inbound", Message.sender == "user",
        Message.raw_meta["staff_payment_link"]["id"].astext == str(event["hub_order_id"]),
        Message.raw_meta["staff_payment_link"]["number"].astext == event["order_number"],
    )
    supplied = event.get("customer_phone")
    if supplied:
        number = to_e164("+" + str(supplied).lstrip("+"))
        if not number:
            return
        candidates = select(Identifier.person_id).where(Identifier.type == "phone",
                                                       Identifier.value.in_([number, *whatsapp_ids(number)]))
        reported = select(Person.id).where(Person.state["reported_contact"]["phone"]["value"].astext == number)
        # Use the indexed message owner for Hub events carrying a buyer phone.
        query = query.where(or_(Message.person_id.in_(candidates), Message.person_id.in_(reported)))
    links = (await db.scalars(query)).all()
    people = {message.person_id for message in links if message.person_id}
    if len(people) != 1:
        return
    when = occurred_at(event)
    for message in links:
        proof = (message.raw_meta or {}).get("staff_payment_link") or {}
        key = proof.get("phone_key")
        if not proof.get("picker") or not key or proof.get("person") != str(message.person_id):
            continue
        supplied = event.get("customer_phone")
        if supplied:
            number = to_e164("+" + str(supplied).lstrip("+"))
            if not number or fingerprint(number) != key:
                continue
        await _lock_key(db, key)
        message = await lock_for_write(db, message)
        proof = (message.raw_meta or {}).get("staff_payment_link") or {}
        if (proof.get("phone_key") != key or proof.get("id") != event["hub_order_id"]
                or proof.get("number") != event["order_number"] or proof.get("person") != str(message.person_id)):
            continue
        seen = proof.get("purchase_seen") or ({"v": "paid"} if proof.get("purchase_paid") else {})
        if _older(when, payment, seen, _PAY_RANK):
            continue
        message.raw_meta = {**message.raw_meta, "staff_payment_link": {**proof,
            "purchase_paid": payment in PAID,
            "purchase_seen": {"v": payment, "at": (when or datetime.now(timezone.utc)).isoformat(),
                              "occurred": when is not None},
        }}
        if payment in PAID:
            await _staff_link(db, message)


async def on_contact(db, person_id):
    if not settings.purchase_phone_link_enabled:
        return
    rows = (await db.scalars(select(OrderEvent).where(
        OrderEvent.person_id == person_id, OrderEvent.channel.in_(SOCIAL),
        OrderEvent.hub_order_id.is_not(None),
    ).order_by(OrderEvent.created_at.desc()))).all()
    for order in rows:
        await _consider(db, order)
        if (await db.get(Person, person_id)).merged_into_id:
            return
    messages = (await db.scalars(select(Message).where(
        Message.person_id == person_id,
        Message.raw_meta["staff_payment_link"]["purchase_paid"].astext == "true",
    ))).all()
    for message in messages:
        await _staff_link(db, message)


async def on_whatsapp(db, identity):
    if not settings.purchase_phone_link_enabled:
        return
    phone = to_e164("+" + identity.external_id.lstrip("+"))
    if not phone:
        return
    await lock_phone(db, phone)
    rows = (await db.scalars(select(OrderEvent).where(
        OrderEvent.wa_id.in_([phone, *whatsapp_ids(phone)]),
        OrderEvent.channel.in_(SOCIAL), OrderEvent.person_id != identity.person_id,
        OrderEvent.hub_order_id.is_not(None),
    ).order_by(OrderEvent.created_at.desc()))).all()
    for order in rows:
        await _consider(db, order)
    pending = (await db.scalars(select(Person).where(
        Person.merged_into_id.is_(None), Person.state["purchase_link"]["phone"].astext == phone,
        Person.state["purchase_link"]["status"].astext == "awaiting_whatsapp",
    ))).all()
    for person in pending:
        key = (person.state or {}).get("purchase_link", {}).get("staff_message_id")
        if key:
            message = await db.get(Message, uuid.UUID(key))
            if message:
                await _staff_link(db, message)


async def pending_link_is_current(db, person_id, link):
    if link.get("staff_message_id"):
        message = await db.get(Message, uuid.UUID(link["staff_message_id"]))
        proof = ((message.raw_meta or {}).get("staff_payment_link") or {}) if message else {}
        return (proof.get("purchase_paid") is True and proof.get("person") == str(person_id)
                and proof.get("id") == link.get("order_id") and proof.get("number") == link.get("order"))
    rows = (await db.scalars(select(OrderEvent).where(
        OrderEvent.person_id == person_id, OrderEvent.hub_order_id == link.get("order_id"),
        OrderEvent.hub_order_number == link.get("order"),
    ))).all()
    return any(confirmed(row) and checkout_phone(row) == link.get("phone") for row in rows)
