"""Hub → Neema event agency (docs/AGENTIC_PARTNER_PLAN.md, Phase A).

Neema finally HEARS what her actions caused. The hub (and our own M-Pesa
reconciler) reports order lifecycle events; the split is law:

  CELEBRATIONS ARE HERS — paid / production_started / shipped / delivered →
  an instant, personally-composed message (announce mode: read-only turn over
  the real conversation, so it sounds like Neema, not a template).

  DISAPPOINTMENTS ARE YOURS — delayed / partial payment / refund request →
  conversation flips to human, a ready draft lands as an internal note, and
  the dashboard is pinged. The human sends; Neema never delivers bad news.

Cross-cutting laws enforced here:
  · 24h window — outside it: approved template (WA_EVENT_TEMPLATE) or a human
    notification. Never a free-form policy breach.
  · Quiet hours (08:00–20:00 Nairobi) — celebrations defer to morning via a
    redis zset drained by `deferred_loop` (leader-locked, multi-worker safe).
  · Idempotent — every event id processed once; a paid celebration also takes
    a per-order guard so hub + M-Pesa double-reporting can't double-thank.

The whole phase is INERT until HUB_EVENTS_SECRET is set.
"""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.core.local_time import nairobi_hour

_log = logging.getLogger("neema.hubevents")

CELEBRATE = {"order.paid", "order.production_started", "order.shipped", "order.delivered"}
ESCALATE = {"order.delayed", "payment.partial", "refund.requested"}
# Mirror the state, send the customer nothing. Confirmation is an internal
# milestone — the buyer already got the thank-you when they paid, and a second
# ping saying "confirmed" reads as a duplicate.
QUIET = {"order.confirmed", "order.cancelled"}

DEFER_ZSET = "hubevents:deferred"
LEADER_KEY = "hubevents:leader"
# Liveness stamp, set on every verified event: the after-sale self-check probe
# reads it to tell a genuinely quiet week apart from a dead hub→Neema webhook.
LAST_EVENT_KEY = "hubevents:last_at"

# What Neema is told happened — she composes the actual message herself, in the
# conversation's own language and register (announce mode = read-only turn).
_EVENT_BRIEF = {
    "order.paid":
        "Their payment{amount} for order {order} has just been received successfully. "
        "Thank them warmly and tell them what happens next (production/preparation "
        "begins; we'll keep them posted).",
    "order.production_started":
        "The workshop has just STARTED PRODUCTION on their order {order}. Share the "
        "good news in one warm line.",
    "order.shipped":
        "Their order {order} has just been SHIPPED{tracking}. Tell them it's on the "
        "way and how to follow it. Ask them to reply when it arrives.{follow}",
    "order.delivered":
        "Their order {order} shows as DELIVERED. Send warm aftercare: hope it serves "
        "them beautifully, we're here for adjustments, and — gently, once — that "
        "a short review or photo would bless us.",
}
_ESCALATE_REASON = {
    "order.delayed": "Order delayed — a human should tell the customer personally",
    "payment.partial": "Partial payment received — a human should reconcile with the customer",
    "refund.requested": "Refund requested — human judgement required",
}


def _nairobi_hour(now: datetime | None = None) -> int:
    return nairobi_hour(now or datetime.now(timezone.utc))


def is_quiet_hours(now: datetime | None = None) -> bool:
    h = _nairobi_hour(now)
    return h < 8 or h >= 20


def next_morning_utc(now: datetime | None = None) -> datetime:
    """The next 08:00 Nairobi, as UTC — when a deferred celebration fires."""
    now = now or datetime.now(timezone.utc)
    nbo = now + timedelta(hours=3)
    morning = nbo.replace(hour=8, minute=0, second=0, microsecond=0)
    if nbo.hour >= 8:
        morning += timedelta(days=1)
    return morning - timedelta(hours=3)


def _completed_without_delivery(event: dict) -> bool:
    # Hub reports both Completed and Delivered as order.delivered. Completion
    # alone can also close a collection or an order updated by staff.
    return (event.get("type") == "order.delivered"
            and event.get("status") == "completed"
            and event.get("fulfillment_status") != "delivered")


def brief_for(event: dict) -> str | None:
    if _completed_without_delivery(event):
        order = event.get("order_number") or "their order"
        return (f"Hub has marked {order} complete. Thank the customer and ask them to "
                "reply once they have received it. Do not claim it was shipped or delivered.")
    tmpl = _EVENT_BRIEF.get(event.get("type") or "")
    if not tmpl:
        return None
    amount = event.get("amount")
    currency = event.get("currency") or "KES"
    tracking = tracking_words(event)
    link = str(event.get("_order_link") or "").strip()
    follow = ""
    if (event.get("type") or "") == "order.shipped":
        # VERIFIED TRACKING ONLY: what the hub's event carries, and the
        # customer's own durable order page. Nothing is invented.
        follow = (" " + ("Give them this tracking detail exactly as written. " if tracking else
                         "The hub gave NO tracking number: do not state, promise or invent one. ")
                  + (f"Include their order page link plainly, where they can follow the order: {link}"
                     if link else ""))
    return tmpl.format(
        order=event.get("order_number") or "their order",
        amount=f" of {currency} {amount:,}" if isinstance(amount, (int, float)) else "",
        tracking=f" (tracking: {tracking})" if tracking else "",
        follow=follow.rstrip(),
    )


def tracking_words(event: dict) -> str:
    """The shipment's tracking detail as the hub's event gave it — a number,
    a carrier, a tracking link — or '' when it gave none. `tracking` may be a
    plain string or an object."""
    t = event.get("tracking")
    d = t if isinstance(t, dict) else {}
    number = " ".join(str((t if isinstance(t, (str, int)) else None)
                          or d.get("number") or d.get("tracking_number")
                          or event.get("tracking_number") or "").split())
    carrier = " ".join(str(d.get("carrier") or d.get("courier") or event.get("carrier")
                           or event.get("courier") or "").split())
    url = " ".join(str(d.get("url") or d.get("tracking_url") or event.get("tracking_url") or "").split())
    if url and not url.lower().startswith(("https://", "http://")):
        url = ""
    parts = [x for x in (carrier, number) if x]
    out = " ".join(parts)
    if url:
        out = (out + " — " if out else "") + url
    return out[:300]


async def quotation_conversation(db, event: dict):
    """Resolve an issued quotation's recipient from its Hub binding."""
    from uuid import UUID

    from app.models.conversation import Conversation
    from app.services.messaging import _normalize_wa_id

    try:
        conversation_id = UUID(event["quotation_conversation_id"])
        person_id = UUID(event["quotation_person_id"])
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    conversation = await db.get(Conversation, conversation_id)
    phone = _normalize_wa_id(event.get("customer_phone") or "")
    if (conversation and conversation.channel == "whatsapp" and conversation.person_id == person_id
            and phone and conversation.wa_id == phone):
        return conversation
    return None


async def _conversation_for_phone(db, phone: str):
    """Newest conversation for this phone's PERSON (any channel) — WhatsApp
    match first (wa_id == E.164 digits), then the identity spine.

    The hub's phone is often the very wa_id Neema pushed, so a handle the phone
    library can't validate (CI/CM pre-renumbering…) is taken on proof of life,
    and a Mexican/Brazilian number is also tried in WhatsApp's legacy form."""
    from app.core.phone import whatsapp_ids
    from app.models.conversation import Conversation
    from app.models.person import Identity, Identifier
    from app.services.identity import to_e164_with_proof
    e164 = await to_e164_with_proof(db, phone or "", "KE")
    if not e164:
        return None
    wa_keys = whatsapp_ids(e164)
    for wa_key in wa_keys:
        conv = (await db.execute(select(Conversation).where(
            Conversation.wa_id == wa_key))).scalar_one_or_none()
        if conv is not None:
            return conv
    person_id = None
    ident = None
    for wa_key in wa_keys:
        ident = (await db.execute(select(Identity).where(
            Identity.channel == "whatsapp", Identity.external_id == wa_key))).scalar_one_or_none()
        if ident is not None:
            break
    if ident is not None:
        person_id = ident.person_id
    else:
        idf = (await db.execute(select(Identifier).where(
            Identifier.type == "phone", Identifier.value == e164))).scalar_one_or_none()
        if idf is not None:
            person_id = idf.person_id
    if person_id is None:
        return None
    return (await db.execute(
        select(Conversation).where(Conversation.person_id == person_id)
        .order_by(Conversation.last_message_at.desc().nullslast()).limit(1)
    )).scalar_one_or_none()


async def _last_inbound_at(db, conv) -> datetime | None:
    from app.models.message import Message, MsgDirection
    where = ((Message.wa_id == conv.wa_id) if conv.channel == "whatsapp" else
             ((Message.channel == conv.channel) & (Message.external_id == conv.external_id)))
    return (await db.execute(
        select(Message.created_at).where(
            where, Message.direction == MsgDirection.inbound)
        .order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()


async def _within_window(db, conv) -> bool:
    last = await _last_inbound_at(db, conv)
    if last is None:
        return False
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - last) < timedelta(hours=24)


def _recipient_of(conv) -> str:
    return conv.wa_id if conv.channel == "whatsapp" else conv.external_id


async def _compose_announcement(db, redis, conv, brief: str) -> str:
    """Announce mode: a read-only turn over the REAL conversation, so the
    message is Neema's own voice, in the customer's language — not a template."""
    from app.agent import runtime
    key = conv.wa_id if conv.channel == "whatsapp" else conv.external_id
    from app.agent.composer import CONTINUATION_NOTE
    text = ("[SYSTEM EVENT — not a customer message. Compose the ONE short, warm "
            "message Neema should send them right now about this. No questions "
            f"unless truly natural, no re-selling.] {brief} " + CONTINUATION_NOTE)
    return (await runtime.run_turn(
        db, redis, wa_id=key, user_text=text, llm=runtime.build_llm(purpose="announce"),
        channel=conv.channel,
        external_id=(None if conv.channel == "whatsapp" else conv.external_id),
        read_only=True)).strip()


async def _notify_agents(redis, title: str, body: str, conv=None) -> None:
    if redis is None:
        return
    payload = {"event": "notification", "type": "hub_event",
               "title": title, "body": body[:200]}
    if conv is not None:
        payload["conv_id"] = str(conv.id)
        payload["wa_id"] = conv.wa_id or conv.external_id
    try:
        await redis.publish("ws:channel:agents:all", json.dumps(payload))
    except Exception:
        pass


async def _outbox_close(db, event_id: str, *, wamid: str | None = None, status: str = "sent",
                        text: str | None = None, error: str | None = None, extra: dict | None = None) -> None:
    """Write how the send ended onto the row that was saved BEFORE it began."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.models.message import Message
    m = (await db.execute(select(Message).where(
        Message.raw_meta["hub_event"].astext == str(event_id))
        .order_by(Message.created_at.desc()).limit(1))).scalar_one_or_none()
    if m is None:
        return
    meta = dict(m.raw_meta or {})
    if wamid and not m.waba_msg_id:
        m.waba_msg_id = wamid
    # Meta's own status may already be on the row (it can arrive before we get here)
    if (meta.get("delivery") or {}).get("status") in (None, "unknown") or status == "failed":
        meta["delivery"] = {"status": status, **({"error": error[:160]} if error else {})}
    meta.update(extra or {})
    m.raw_meta = meta
    flag_modified(m, "raw_meta")
    if text:
        m.text = text
    await db.commit()


async def _celebrate(db, redis, conv, event: dict, *, durable: bool = False) -> dict:
    """Tell the customer the good news. `durable`: the caller is the event
    inbox (services/hub_inbox), which keeps the event on disk — so a
    quiet-hours deferral and the one-thank-you-per-order guard are ITS
    records, not Redis keys that a failed send would leave burned."""
    from app.services import messaging as svc
    if event.get("type") == "order.shipped" and not event.get("_order_link"):
        # the customer's own durable order page rides the shipping news
        link = await _order_link_for(db, event)
        if link:
            event = {**event, "_order_link": link}
    brief = brief_for(event)
    if not brief:
        return {"handled": False, "reason": "unknown_event"}

    # Which deal a payment closes is decided from the ORDER, before this
    # (settle_paid) — never from whichever deal happens to be open in the chat.
    if event.get("type") == "order.paid":
        # After the yes, only service: every pending sales nudge is withdrawn
        # with its reason (audit verification, 2026-11-06).
        try:
            from app.services.actions import withdraw_routine
            await withdraw_routine(db, conv.id, why="order paid")
        except Exception:
            pass

    # The tailor's call-back: six days after delivery, ask how it fits. Planned
    # here (whatever send mode the delivery news itself takes) and executed by
    # the initiative scheduler with its own window/quiet-hour rules.
    if event.get("type") == "order.delivered" and not _completed_without_delivery(event):
        try:
            await _plan_fit_check(db, redis, conv, event)
        except Exception:
            _log.warning("fit-check planning failed for %s", event.get("order_number"))

    # Quiet hours FIRST — deferring must never burn the celebration guard, or
    # the morning drain finds its own footprint and swallows the thank-you.
    if is_quiet_hours():
        if not durable:
            await defer(redis, event)
        return {"handled": True, "deferred": "quiet_hours"}

    # Paid events can arrive from BOTH the hub and the M-Pesa reconciler —
    # one thank-you per order, whoever reports first.
    if event.get("type") == "order.paid" and redis is not None and not durable:
        guard = f"celebrated:paid:{event.get('order_number') or _recipient_of(conv)}"
        try:
            if not await redis.set(guard, "1", nx=True, ex=86400):
                return {"handled": False, "reason": "already_celebrated"}
        except Exception:
            pass

    # The thank-you carries their receipt — proof of payment in one tap.
    receipt = ""
    if event.get("type") == "order.paid":
        receipt = await _receipt_link_for(db, redis, event)
        if receipt:
            brief += (f" Include their receipt link plainly in the message: "
                      f"{receipt}")

    in_window = await _within_window(db, conv)
    recipient = _recipient_of(conv)
    from app.services import outreach_log as ol
    # Order news is transactional — it is never held behind a sales cap — but
    # a customer who asked for no messages gets it from a person.
    try:
        from app.services import intent as _intent
        if await _intent.opted_out(db, redis, conv, fail_closed=True):
            await _notify_agents(redis, "🔕 Order update for an opted-out customer",
                                 f"{event.get('order_number') or ''}: {brief} — they asked "
                                 "for no automated messages; please tell them yourself.", conv)
            return {"handled": True, "sent": "notified_human", "customer_told": False, "reason": "opted_out"}
    except Exception:
        pass
    _stamp = ol.stamp("hub_events", ol.TRANSACTIONAL, reference=event.get("order_number"),
                      kind=event.get("type"))
    if event.get("id"):
        _stamp["hub_event"] = str(event["id"])     # the row this event's news went out in

    # Outside the 24 h window no automated Messenger / Instagram message is
    # allowed: Meta sunset POST_PURCHASE_UPDATE (with CONFIRMED_EVENT_UPDATE and
    # ACCOUNT_UPDATE) on 2026-04-27 — every send carrying it answers error 100,
    # so these order updates were silently failing. HUMAN_AGENT (7 days) is for
    # a real person only, so a person is asked below.
    destination = await _shipment_destination(db, conv, event) if event.get("type") == "order.shipped" else ""
    if in_window:
        text = await _compose_announcement(db, redis, conv, brief)
        if not text:
            return {"handled": False, "reason": "compose_failed"}
        # an announcement is composed read-only and never met the gate: the
        # deterministic rules at least (verification pass 1, finding 1.3)
        from app.agent.review import initiated_issues
        _issues = initiated_issues(text, paid_known=str(event.get("type") or "").endswith(".paid"),
                                   status_known=True)       # the hub's event IS the status
        try:
            # THE POLICY LAYER (agent/policy.py) — audit C1, 2026-11-20
            from app.agent import policy as _pol
            _p_find = _pol.evaluate(text, route=_pol.HUB_EVENT, status_known=True,
                                    source_text=f"{brief} {json.dumps(event, default=str)}")
            if _p_find:
                _p_held = _pol.enforced(_p_find)
                await _pol.record(redis, _p_find, route=_pol.HUB_EVENT, channel=conv.channel,
                                  key=str(recipient or ""), ref=str(event.get("order_number") or ""))
                if _p_held:
                    _issues["hard"] = list(_issues["hard"]) + [f"policy {f['policy']}" for f in _p_held]
        except Exception as _exc:
            _log.info("policy check skipped on a hub announcement: %s", _exc)
        if _issues["hard"]:
            await _notify_agents(redis, "✋ " + (event.get("type") or "hub event"),
                                 f"{event.get('order_number') or ''}: the drafted announcement was held by "
                                 f"the rules ({', '.join(_issues['hard'])}) — please send it yourself. ({brief})", conv)
            return {"handled": True, "sent": "notified_human", "customer_told": False,
                    "reason": "rules:" + ",".join(_issues["hard"])}
        if destination:
            text += f"\n\nShipping address: {destination}"
        if durable:
            # THE ROW IS WRITTEN BEFORE THE SEND (second review, 2026-11-30): a
            # crash after Meta accepts the message used to leave nothing — the
            # retry sent it again. The row waits as "unknown" until the send's
            # own answer (or Meta's delivery status) settles it.
            _eid = str(event.get("id") or "")
            _stamp["delivery"] = {"status": "unknown", "sending": True}
            if conv.channel == "whatsapp":
                await svc.save_outbound_message(db, redis, recipient, text, waba_msg_id=None, raw_meta=_stamp)
            else:
                await svc.save_outbound_channel_message(db, redis, conv.channel, recipient, text, raw_meta=_stamp)
            try:
                if conv.channel == "whatsapp":
                    wamid = await svc._send_waba(recipient, text)
                else:
                    from app.services.meta_send import send_to_channel
                    wamid = await send_to_channel(conv.channel, recipient, text)
            except svc.SendOutcomeUnknown:
                return {"handled": True, "sent": "unknown", "customer_told": None}
            except Exception as exc:
                await _outbox_close(db, _eid, status="failed", error=f"{type(exc).__name__}: {exc}")
                raise
            await _outbox_close(db, _eid, wamid=wamid, status="sent")
        elif conv.channel == "whatsapp":
            try:
                wamid = await svc._send_waba(recipient, text)
            except svc.SendOutcomeUnknown as exc:
                _stamp["delivery"] = {"status": "unknown", "error": str(exc)[:120]}
                await svc.save_outbound_message(db, redis, recipient, text, waba_msg_id=None,
                                                raw_meta=_stamp)
                return {"handled": True, "sent": "unknown", "customer_told": None}
            await svc.save_outbound_message(db, redis, recipient, text, waba_msg_id=wamid,
                                            raw_meta=_stamp)
        else:
            from app.services.meta_send import send_to_channel
            try:
                provider_id = await send_to_channel(conv.channel, recipient, text)
            except svc.SendOutcomeUnknown as exc:
                _stamp["delivery"] = {"status": "unknown", "error": str(exc)[:120]}
                await svc.save_outbound_channel_message(db, redis, conv.channel, recipient, text,
                                                        raw_meta=_stamp)
                return {"handled": True, "sent": "unknown", "customer_told": None}
            await svc.save_outbound_channel_message(db, redis, conv.channel, recipient, text,
                                                    raw_meta=_stamp, provider_reply_id=provider_id)
        _log.info("hub event %s → celebrated in-window to %s", event.get("type"), recipient)
        return {"handled": True, "sent": "freeform", "customer_told": True}

    if conv.channel == "whatsapp" and settings.wa_event_template:
        from app.services import templates as _templates
        # the thread carries no name of its own: the customer's saved name
        _name = getattr(conv, "contact_name", None)
        if not _name and db is not None:
            try:
                from app.models.user import User
                _name = (await db.execute(select(User.name).where(
                    User.wa_id == conv.wa_id).limit(1))).scalar_one_or_none()
            except Exception:
                _name = None
        name = _templates.first_name_param(_name)
        status_word = {
            "order.paid": "payment received — thank you! Production begins",
            "order.production_started": "in production at our workshop",
            "order.shipped": "shipped and on its way to you. Please reply when it arrives",
            "order.delivered": "delivered — we hope it serves you beautifully",
        }.get(event.get("type") or "", "updated")
        if _completed_without_delivery(event):
            status_word = "marked complete. Please reply once you have received it"
        if destination:
            status_word += f". Shipping address: {destination}"
        if receipt:
            status_word += f". Receipt: {receipt}"
        if event.get("type") == "order.shipped":
            # the same verified detail the in-window message carries
            _trk = tracking_words(event)
            if _trk:
                status_word += f". Tracking: {_trk}"
            if event.get("_order_link"):
                status_word += f". Follow your order: {event['_order_link']}"
        params = [name, _templates.order_number_param(event.get("order_number")), status_word]
        _pre = False
        if durable and _templates.for_purpose("order_update") is not None:
            # on record before the send, as above
            _stamp["delivery"] = {"status": "unknown", "sending": True}
            await svc.save_outbound_message(db, redis, recipient,
                                            f"[order update template] {status_word}",
                                            waba_msg_id=None, raw_meta=_stamp)
            _pre = True
        try:
            rendered, wamid, tpl = await _templates.send(recipient, "order_update", params)
        except svc.SendOutcomeUnknown as exc:
            if not _pre:
                _stamp["delivery"] = {"status": "unknown", "error": str(exc)[:120]}
                await svc.save_outbound_message(db, redis, recipient,
                                                f"[order update template — delivery not confirmed] {status_word}",
                                                waba_msg_id=None, raw_meta=_stamp)
            return {"handled": True, "sent": "unknown", "customer_told": None}
        except _templates.TemplateRefused as exc:
            if _pre:
                await _outbox_close(db, str(event.get("id") or ""), status="failed", error=str(exc))
            await _notify_agents(redis, "💰 " + (event.get("type") or "hub event"),
                                 f"{event.get('order_number') or ''}: template refused "
                                 f"({exc}) — send the good news manually. ({brief})", conv)
            return {"handled": True, "sent": "notified_human", "customer_told": False, "reason": str(exc)}
        # The thread stores what the customer read, tagged as a template.
        _stamp["template"] = _templates.meta(tpl, params)
        if _pre:
            await _outbox_close(db, str(event.get("id") or ""), wamid=wamid, status="sent", text=rendered,
                                extra={"template": _stamp["template"]})
        else:
            await svc.save_outbound_message(db, redis, recipient, rendered, waba_msg_id=wamid,
                                            raw_meta=_stamp)
        return {"handled": True, "sent": "template", "customer_told": True}

    await _notify_agents(
        redis, "💰 " + (event.get("type") or "hub event"),
        f"{event.get('order_number') or ''}: "
        + ("outside the 24h window and no event template"
           if conv.channel == "whatsapp" else
           "outside the 24h window — only a person may message them now")
        + f" — send the good news manually. ({brief})", conv)
    return {"handled": True, "sent": "notified_human", "customer_told": False}


# ── The order's state, and the order of events ──────────────────────────────
# Three things the hub reports about an order, each with its own clock: an
# older "shipped" must not undo "delivered", but a payment that arrives after
# the parcel shipped is still news.
_PAY_RANK = {"unpaid": 0, "pending": 0, "partial": 1, "partially_paid": 1, "deposit": 1,
             "paid": 2, "completed": 2, "settled": 2, "refunded": 3}
_FULFIL_RANK = {"pending": 0, "unfulfilled": 0, "processing": 1, "in_production": 1, "production": 1,
                "ready": 2, "shipped": 3, "in_transit": 3, "dispatched": 3, "delivered": 4}
# the hub's `orders.status` carries the whole lifecycle (its OrderObserver:
# confirmed → processing → shipped → delivered / completed; cancelled)
_ORDER_RANK = {"pending": 0, "confirmed": 1, "processing": 2, "shipped": 3, "delivered": 4,
               "completed": 5, "cancelled": 9}
_COLS = (("status", "hub_status", "status", _ORDER_RANK),
         ("payment_status", "hub_payment_status", "payment", _PAY_RANK),
         ("fulfillment_status", "hub_fulfillment_status", "fulfillment", _FULFIL_RANK))
# what an event says by its TYPE, when it carries no status field of its own
_IMPLIES = {"order.paid": ("payment", "paid"), "payment.partial": ("payment", "partial"),
            "order.production_started": ("fulfillment", "in_production"),
            "order.shipped": ("fulfillment", "shipped"), "order.delivered": ("fulfillment", "delivered"),
            "order.confirmed": ("status", "confirmed"), "order.cancelled": ("status", "cancelled")}
_RANKS = {"status": _ORDER_RANK, "payment": _PAY_RANK, "fulfillment": _FULFIL_RANK}


def occurred_at(event: dict) -> datetime | None:
    """When the hub says this happened, if the event says."""
    from app.services.repair_window import _parse
    for k in ("occurred_at", "event_at", "timestamp"):
        d = _parse(event.get(k)) if event.get(k) else None
        if d is not None:
            return d
    return None


def _older(when, value: str, seen: dict | None, rank: dict) -> bool:
    """Is this report older than what is already recorded for its dimension?
    The hub's own times decide when both are known; otherwise the lifecycle
    order does (delivered is never followed by shipped)."""
    from app.services.repair_window import _parse
    seen = seen or {}
    last = _parse(seen.get("at")) if seen.get("occurred") else None
    if when is not None and last is not None:
        return when < last
    a, b = rank.get(str(value or "").lower()), rank.get(str(seen.get("v") or "").lower())
    return a is not None and b is not None and a < b


async def _order_rows(db, event: dict) -> list:
    """Neema's order records this event names — by the hub's order id, and by
    its number."""
    from sqlalchemy import or_
    from app.models.order_event import OrderEvent
    number = (event.get("order_number") or "").strip()
    hub_id = event.get("hub_order_id")
    conds = []
    if hub_id:
        conds.append(OrderEvent.hub_order_id == hub_id)
    if number:
        conds.append(OrderEvent.hub_order_number == number)
    if not conds:
        return []
    return list((await db.execute(
        select(OrderEvent).where(or_(*conds)).order_by(OrderEvent.created_at.asc()))).scalars().all())


def match_order(rows: list, event: dict) -> tuple[str, object]:
    """("exact", row) when the event names ONE hub order Neema holds;
    ("ambiguous", None) when its id and its number point at different hub
    orders, or one number is on two; ("none", None) when Neema has no record
    of it (a till or web order)."""
    if not rows:
        return "none", None
    ids = {r.hub_order_id for r in rows if r.hub_order_id}
    hub_id = event.get("hub_order_id")
    if hub_id:
        mine = [r for r in rows if r.hub_order_id == hub_id]
        if not mine or len(ids) > 1:
            return "ambiguous", None
        rows = mine
    elif len(ids) != 1:
        return "ambiguous", None
    pushed = [r for r in rows if (r.hub_push_status or "") == "pushed"]
    return "exact", (pushed or rows)[0]


async def apply_order_state(db, event: dict) -> dict:
    """Write what the HUB says about this order onto our own row(s) — unless
    it is older than what is already there.

    Runs for EVERY order event, before any conversation lookup. That ordering
    is the whole point: 23 of 27 order.paid events in a month returned
    {'handled': False, 'reason': 'no_conversation'} with HTTP 200 — the hub
    saw success, the customer got no message, and the STATUS was thrown away
    with it. A missing conversation should cost a message, never the state.

    Deliberately does NOT touch OrderEvent.status: that is the operator's own
    triage flag, set by hand in the Orders modal, and clobbering it would
    destroy human work. Hub truth lives in its own columns.

    Returns {"mirrored", "stale", "match", "order"}: `stale` is true when the
    event's own news (its payment, its fulfilment step) is older than what the
    record already holds — nothing is undone and nobody is told old news.
    """
    from sqlalchemy.orm.attributes import flag_modified
    out = {"mirrored": False, "stale": False, "match": "none", "order": None, "paid_before": False}
    number = (event.get("order_number") or "").strip()
    if not number and not event.get("hub_order_id"):
        return out
    try:
        rows = await _order_rows(db, event)
    except Exception:
        _log.warning("could not read the order for %s", number or event.get("hub_order_id"), exc_info=True)
        return out
    out["match"], out["order"] = match_order(rows, event)
    if out["match"] == "ambiguous":
        return out                       # which order is it? nothing is written on a guess
    when = occurred_at(event)
    now = datetime.now(timezone.utc)
    completion_only = _completed_without_delivery(event)
    own_dim, own_val = ("status", "completed") if completion_only else _IMPLIES.get(event.get("type") or "", (None, None))
    changed = False
    # was this order already known to be paid before this event? (the hub
    # reports a staff-recorded payment only as the state riding another event)
    _first = out["order"] or (rows[0] if rows else None)
    _prev = (((_first.state or {}).get("hub_seen") or {}).get("payment") or {}).get("v") \
        if _first is not None and isinstance(_first.state, dict) else None
    _prev = _prev or (getattr(_first, "hub_payment_status", None) if _first is not None else None)
    out["paid_before"] = _PAY_RANK.get(str(_prev or "").lower(), 0) >= 2
    for r in rows:
        st = dict(r.state or {})
        seen = dict(st.get("hub_seen") or {})
        touched = False
        for key, col, dim, rank in _COLS:
            val = event.get(key) or (own_val if dim == own_dim else None)
            if not val:
                continue
            if _older(when, val, seen.get(dim), rank):
                if dim == own_dim:
                    out["stale"] = True
                continue
            if event.get(key):
                setattr(r, col, event[key])
                out["mirrored"] = True
            seen[dim] = {"v": str(val), "at": (when or now).isoformat(timespec="seconds"),
                         "occurred": when is not None}
            touched = True
        if event.get("public_url") and r.hub_public_url != event["public_url"]:
            r.hub_public_url = event["public_url"]
            out["mirrored"] = touched = True
        if touched:
            st["hub_seen"] = seen
            r.state = st
            flag_modified(r, "state")
            r.hub_status_at = now
            changed = True
    if not changed:
        return out
    try:
        await db.commit()
    except Exception:
        _log.warning("could not mirror hub state for %s", number or event.get("hub_order_id"), exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
        out["mirrored"] = False
        return out
    if not out["stale"] and (
            (event.get("type") == "order.delivered" and not completion_only)
            or str(event.get("fulfillment_status") or "").lower() == "delivered"):
        from app.models.order_event import OrderEvent
        conds = []
        if event.get("hub_order_id"):
            conds.append(OrderEvent.hub_order_id == event["hub_order_id"])
        if number:
            conds.append(OrderEvent.hub_order_number == number)
        await _stamp_delivered(conds, event)
    return out


async def _mirror_order_state(db, event: dict) -> bool:
    """Did this event change what our record says the hub says?"""
    return bool((await apply_order_state(db, event))["mirrored"])


# ── Paid: the exact order, then ITS deal ─────────────────────────────────────

def paid_in_full(event: dict, order) -> bool | None:
    """True when the event says the order is settled; False when it says a
    part was paid; None when it does not say enough to tell."""
    etype = event.get("type") or ""
    ps = str(event.get("payment_status") or "").strip().lower()
    if etype == "payment.partial" or _PAY_RANK.get(ps) == 1:
        return False
    if _PAY_RANK.get(ps) == 2:
        return True
    if ps:
        return None
    if etype != "order.paid":
        return None
    amount, total = event.get("amount"), getattr(order, "hub_total", None)
    ccy, order_ccy = str(event.get("currency") or "").upper(), str(getattr(order, "hub_currency", None) or "").upper()
    try:
        if amount is not None and total is not None and (not ccy or not order_ccy or ccy == order_ccy) \
                and float(amount) + 0.5 < float(total):
            return None          # "paid", but for less than the order: not ours to call settled
    except (TypeError, ValueError):
        pass
    return True


def payment_outcome(event: dict, order) -> str:
    """ONE reading of a payment report, for the deal AND for what the
    customer is told: "full" | "partial" | "unconfirmed"."""
    full = paid_in_full(event, order)
    return "full" if full is True else ("partial" if full is False else "unconfirmed")


async def _deal_of(db, order) -> tuple[object, str]:
    """(deal, how) for this order: the deal it was placed under; else the one
    open deal of this customer when this is their only unsettled order.
    (None, why) when it cannot be told which deal the money belongs to."""
    from sqlalchemy import or_
    from app.models.conversation import Conversation
    from app.models.deal import Deal
    from app.models.order_event import OrderEvent
    linked = (order.state or {}).get("deal_id") if isinstance(order.state, dict) else None
    if linked:
        import uuid as _uuid
        try:
            deal = await db.get(Deal, _uuid.UUID(str(linked)))
        except (ValueError, TypeError):
            deal = None
        return (deal, "linked") if deal is not None else (None, "linked deal not found")
    who = [Conversation.wa_id == order.wa_id]
    if order.person_id is not None:
        who.append(Conversation.person_id == order.person_id)
    conv_ids = list((await db.execute(select(Conversation.id).where(or_(*who)))).scalars().all())
    if not conv_ids:
        return None, "no conversation for this order"
    deals = list((await db.execute(select(Deal).where(
        Deal.status == "open", Deal.conversation_id.in_(conv_ids)))).scalars().all())
    if not deals:
        return None, "no open deal"
    mine = [OrderEvent.wa_id == order.wa_id]
    if order.person_id is not None:
        mine.append(OrderEvent.person_id == order.person_id)
    others = (await db.execute(select(OrderEvent.hub_order_id, OrderEvent.hub_payment_status).where(
        or_(*mine), OrderEvent.hub_order_id.isnot(None),
        OrderEvent.hub_order_id != order.hub_order_id))).all()
    unsettled = {oid for oid, ps in others if _PAY_RANK.get(str(ps or "").lower(), 0) < 2}
    if len(deals) > 1 or unsettled:
        return None, (f"{len(deals)} open deals" if len(deals) > 1
                      else "another unpaid order in the same chat")
    return deals[0], "only_open_deal"


async def settle_paid(db, event: dict, match: str, order) -> dict:
    """A payment marks a deal WON only when it is matched to the exact hub
    order, the order is paid in full, and that order's deal is known.
    Anything less is said — {"won": False, "staff": "<why a person must look>"}
    — and nothing is closed on a guess."""
    number = event.get("order_number") or event.get("hub_order_id") or "?"
    if match != "exact" or order is None:
        why = ("its order id and number point at different orders" if match == "ambiguous"
               else "Neema has no record of this order")
        return {"won": False, "why": "no_exact_order",
                "staff": f"Payment reported for order {number}, but {why}. No deal was closed — "
                         "please match it by hand."}
    full = paid_in_full(event, order)
    if full is False:
        return {"won": False, "why": "partial"}
    if full is None:
        return {"won": False, "why": "not_confirmed_full",
                "staff": f"A payment was reported for order {number}, but not that it settles the order "
                         "in full. The deal stays open — please confirm the balance."}
    try:
        deal, how = await _deal_of(db, order)
    except Exception:
        _log.warning("deal lookup failed for order %s", number, exc_info=True)
        deal, how = None, "the deal could not be read"
    from app.services import purchase_link
    if purchase_link.checkout_phone(order):
        await purchase_link.on_paid(db, order, event)
        await db.commit()
    if deal is None:
        if how in ("no open deal", "no conversation for this order"):
            return {"won": False, "why": "no_deal"}
        return {"won": False, "why": "ambiguous_deal",
                "staff": f"Order {number} is paid, but it is not clear which deal it closes ({how}). "
                         "No deal was closed — please mark the right one won."}
    if deal.status != "won":
        deal.stage = "won"
        deal.status = "won"
        deal.blocking = None
        deal.next_action = None
    try:
        from sqlalchemy.orm.attributes import flag_modified
        st = dict(order.state or {})
        st.setdefault("deal_id", str(deal.id))
        st["won_by_event"] = str(event.get("id") or "")
        order.state = st
        flag_modified(order, "state")
        await db.commit()
    except Exception:
        _log.warning("deal %s not marked won for order %s", getattr(deal, "id", "?"), number, exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
        return {"won": False, "why": "error"}
    return {"won": True, "deal_id": str(deal.id), "how": how}


async def _stamp_delivered(conds: list, event: dict) -> None:
    """Keep WHEN the hub said this order was delivered — once, never moved by
    a later event. The 14-day repair window is counted from it
    (services/repair_window). Its own session; never raises."""
    try:
        from sqlalchemy import or_, select
        from sqlalchemy.orm.attributes import flag_modified
        from app.database import AsyncSessionLocal
        from app.models.order_event import OrderEvent
        from app.services.repair_window import _parse
        when = (_parse(event.get("delivered_at")) or _parse(event.get("occurred_at"))
                or datetime.now(timezone.utc))
        async with AsyncSessionLocal() as db2:
            rows = (await db2.execute(select(OrderEvent).where(or_(*conds)))).scalars().all()
            changed = False
            for r in rows:
                st = dict(r.state or {})
                if st.get("delivered_at"):
                    continue
                st["delivered_at"] = when.isoformat(timespec="seconds")
                r.state = st
                flag_modified(r, "state")
                changed = True
            if changed:
                await db2.commit()
    except Exception as exc:
        _log.warning("delivered date not kept for %s: %s", event.get("order_number"), exc)


async def _receipt_link_for(db, redis, event: dict) -> str:
    """A SHORT link to the customer's receipt (the hub /pay page in its paid
    state), to ride along with the payment thank-you. Resolved from the order
    row Neema stored at push time and shortened through the existing
    /api/o/{ref} redirect so the chat shows a clean link, not a token monster.
    Returns '' when anything is missing — the thank-you sends regardless."""
    try:
        from sqlalchemy import select
        number = (event.get("order_number") or "").strip()
        if not number:
            return ""
        from app.models.order_event import OrderEvent
        row = (await db.execute(
            select(OrderEvent).where(OrderEvent.hub_order_number == number)
            .order_by(OrderEvent.created_at.desc()).limit(1))).scalar_one_or_none()
        from app.routers.order_link import customer_link
        target = customer_link(row) if row else ""
        if not target and event.get("receipt_number") and event.get("invoice_number"):
            from urllib.parse import urlsplit
            public_url = str(event.get("public_url") or "")
            expected = urlsplit(settings.hub_api_url)
            actual = urlsplit(public_url)
            if ((actual.scheme, actual.netloc) == (expected.scheme, expected.netloc)
                    and actual.path.startswith("/order/") and not (actual.query or actual.fragment)):
                target = public_url
        if not target:
            return ""
        base = (settings.media_public_url or "").rstrip("/")
        if redis is None or not base or (base and target.startswith(f"{base}/api/r/")):
            return target          # the order's own durable short link: nothing to expire
        import secrets
        ref = secrets.token_hex(3).upper()
        await redis.set(f"waref:{ref}", json.dumps({"target": target}),
                        ex=90 * 24 * 3600)
        return f"{base}/api/o/{ref}"
    except Exception:
        return ""


async def _order_link_for(db, event: dict) -> str:
    """The customer's durable order page for the order this event names (the
    link Neema gave them at checkout). '' when Neema holds no such order, the
    match is not exact, or its link is being held back."""
    try:
        match, row = match_order(await _order_rows(db, event), event)
        if match != "exact" or row is None:
            return ""
        if isinstance(row.state, dict) and row.state.get("link_held"):
            return ""
        from app.routers.order_link import customer_link
        return customer_link(row) or ""
    except Exception:
        return ""


async def _shipment_destination(db, conv, event: dict) -> str:
    """Read only the shipping address on the exact order for this recipient."""
    from httpx import AsyncClient

    from app.core.phone import same_number
    from app.services import payment_picker as picker

    oid, number = event.get("hub_order_id"), event.get("order_number")
    if db is None or not picker.order_id(oid) or not number or not settings.hub_api_url or not settings.hub_api_token:
        return ""
    match, row = match_order(await _order_rows(db, event), event)
    if match != "exact" or row.hub_order_number != number:
        return ""
    if not same_number(row.wa_id, event.get("customer_phone"), proven=True):
        return ""
    if conv.channel == "whatsapp":
        if not same_number(conv.wa_id, row.wa_id, proven=True):
            return ""
    elif not row.person_id or row.person_id != conv.person_id:
        return ""
    try:
        async with AsyncClient(timeout=4) as client:
            order = await picker.order_detail(client, oid, number)
    except picker.LookupUnavailable:
        _log.warning("Could not verify shipping address for order %s", oid)
        return ""
    if order.get("status") in {"cancelled", "canceled", "refunded"} or order.get("delivery_type") in {"pickup", "collection"}:
        return ""
    line = order.get("shipping_address_line1")
    if not isinstance(line, str) or not line.strip():
        return ""
    fields = ("shipping_address_line1", "shipping_address_line2", "shipping_city",
              "shipping_state", "shipping_postal_code", "shipping_country_code")
    parts = [" ".join(order[field].split()) for field in fields if isinstance(order.get(field), str)]
    return ", ".join(dict.fromkeys(part for part in parts if part))[:240]


async def staff_note(db, redis, conv, text: str, *, title: str = "⚠️ Hub event needs a person") -> None:
    """Something a person must settle: a flag on the thread when there is
    one (it stays in the Activity log), and the dashboard ping either way."""
    try:
        if conv is not None and db is not None:
            from app.models.intercept import Intercept, InterceptAction
            db.add(Intercept(conversation_id=conv.id, action=InterceptAction.flag, note=text))
            await db.commit()
    except Exception:
        _log.warning("staff flag not recorded", exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass
    await _notify_agents(redis, title, text, conv)


FIT_CHECK_DAYS = 6


async def _plan_fit_check(db, redis, conv, event: dict) -> None:
    """Plan the after-delivery fit check — the relationship moment of a
    made-to-measure business. One per order (redis guard); rides the existing
    AgentAction scheduler, so approval gates and quiet hours apply there."""
    number = event.get("order_number") or ""
    if redis is not None:
        try:
            if not await redis.set(f"fitcheck:{number or _recipient_of(conv)}", "1",
                                   nx=True, ex=30 * 86400):
                return
        except Exception:
            pass
    from app.services.actions import plan
    await plan(db, conversation_id=conv.id, kind="fit_check", source="hub",
               due_at=datetime.now(timezone.utc) + timedelta(days=FIT_CHECK_DAYS),
               dedupe_key=f"care:{number or _recipient_of(conv)}"[:80],
               reason=(f"Order {number} was delivered {FIT_CHECK_DAYS} days ago — ask "
                       "warmly whether it fits and serves well, and offer our free "
                       "adjustment if anything needs it. Care, not selling."))


async def _escalate(db, redis, conv, event: dict) -> dict:
    from datetime import datetime as _dt
    from app.models.conversation import InterceptMode
    from app.models.intercept import Intercept, InterceptAction
    from app.models.message import Message, MsgDirection, MsgSender

    reason = _ESCALATE_REASON.get(event.get("type") or "", "Hub event needs a human")

    if conv.intercept_mode != InterceptMode.human:
        conv.intercept_mode = InterceptMode.human
        conv.assigned_agent_id = None
        conv.intercept_since = _dt.now(timezone.utc)
        db.add(Intercept(conversation_id=conv.id, agent_id=None,
                         action=InterceptAction.intercept, note=reason))

    # A ready draft, saved as an internal NOTE (never reaches the model or the
    # customer) — the human reads, edits, sends.
    draft = ""
    try:
        brief = (f"{reason}. Order {event.get('order_number') or ''}. "
                 "Draft the empathetic message a human could send — "
                 "acknowledge specifically, no false promises.")
        draft = await _compose_announcement(db, redis, conv, brief)
    except Exception:
        pass
    note_text = f"⚠️ {reason}" + (f"\n\nSuggested reply (edit before sending):\n{draft}" if draft else "")
    db.add(Message(
        channel=conv.channel, wa_id=conv.wa_id,
        external_id=getattr(conv, "external_id", None),
        person_id=conv.person_id, conversation_id=conv.id,
        direction=MsgDirection.outbound, sender=MsgSender.human_agent,
        text=note_text, media_type="note",
    ))
    await db.commit()

    await _notify_agents(redis, "⚠️ " + reason,
                         f"{event.get('order_number') or ''} — conversation is ready "
                         "for pickup with a suggested reply attached.", conv)
    if redis is not None:
        try:
            await redis.publish(f"ws:channel:{conv.id}", json.dumps({
                "type": "intercept_changed", "conversationId": str(conv.id),
                "mode": "human", "assignedAgentId": None,
                "eventKind": "intercept", "eventReason": reason}))
        except Exception:
            pass
    return {"handled": True, "escalated": True}


async def handle_event(db, redis, event: dict) -> dict:
    """Route one event. Never raises — the webhook must always ack."""
    try:
        etype = event.get("type") or ""
        eid = str(event.get("id") or "")
        # A price/product edit in the hub must reach Neema NOW, not when the
        # 10-minute catalogue cache expires (owner rule: memory changes when
        # the price changes). The hub fires catalog.updated on product save;
        # busting the working cache makes the very next quote re-fetch. The
        # 7-day last-good mirror is left alone — it refreshes on that load,
        # and during an outage a stale price beats no catalogue at all.
        if etype in ("catalog.updated", "product.updated"):
            if redis is not None:
                try:
                    await redis.delete("hub:catalog")
                    await redis.set(LAST_EVENT_KEY,
                                    datetime.now(timezone.utc).isoformat(),
                                    ex=30 * 86400)
                except Exception:
                    pass
            _log.info("hub %s — catalogue cache busted; next quote is fresh", etype)
            return {"handled": True, "action": "catalog_cache_busted"}
        # Mirror FIRST — before the event-type gate and before the conversation
        # lookup, both of which used to discard the status along with the event.
        applied = await apply_order_state(db, event)
        mirrored = applied["mirrored"]

        if etype in QUIET:
            return {"handled": True, "action": "state_mirrored", "mirrored": mirrored}
        if not eid or (etype not in CELEBRATE and etype not in ESCALATE):
            return {"handled": bool(mirrored), "reason": "unknown_event",
                    "mirrored": mirrored}
        if applied["stale"]:
            # older than what the record already holds: nothing undone, nobody told
            return {"handled": True, "action": "stale", "mirrored": mirrored}
        if redis is not None:
            try:
                # Stamp before dedup — a retried duplicate still proves the
                # hub→Neema wiring is alive.
                await redis.set(LAST_EVENT_KEY,
                                datetime.now(timezone.utc).isoformat(), ex=30 * 86400)
            except Exception:
                pass
        if redis is not None:
            try:
                if not await redis.set(f"hubevent:seen:{eid}", "1", nx=True, ex=7 * 86400):
                    return {"handled": False, "reason": "duplicate"}
            except Exception:
                pass
        if "quotation_conversation_id" in event or "quotation_person_id" in event:
            conv = await quotation_conversation(db, event)
        else:
            conv = await _conversation_for_phone(db, event.get("customer_phone") or "")
        if etype == "order.paid":
            # the exact order, then ITS deal — before any thank-you
            settled = await settle_paid(db, event, applied["match"], applied["order"])
            if settled.get("staff"):
                await staff_note(db, redis, conv, settled["staff"], title="💰 Payment needs matching")
            # ONE OUTCOME governs the deal and the message: a part payment
            # labelled order.paid is a part payment — never the paid thank-you
            outcome = payment_outcome(event, applied["order"])
            if outcome == "partial":
                etype = "payment.partial"
                event = {**event, "type": "payment.partial"}
            elif outcome == "unconfirmed":
                return {"handled": True, "sent": "notified_human", "customer_told": False,
                        "reason": "payment_not_confirmed_full", "mirrored": mirrored}
        if conv is None:
            await _notify_agents(redis, "Hub event — no conversation",
                                 f"{etype} for {event.get('order_number') or '?'} "
                                 f"({event.get('customer_phone') or 'no phone'}) — "
                                 "no matching customer thread.")
            # The state is already mirrored above; only the customer message
            # is lost, and a human has been told.
            return {"handled": False, "reason": "no_conversation",
                    "mirrored": mirrored}
        if etype in CELEBRATE:
            return await _celebrate(db, redis, conv, event)
        return await _escalate(db, redis, conv, event)
    except Exception as exc:
        _log.exception("hub event handling failed: %s", exc)
        return {"handled": False, "reason": "error"}


# ── Quiet-hours deferral ─────────────────────────────────────────────────────


async def defer(redis, event: dict) -> None:
    if redis is None:
        return
    try:
        due = next_morning_utc().timestamp()
        await redis.zadd(DEFER_ZSET, {json.dumps(event): due})
        _log.info("hub event %s deferred to morning", event.get("id"))
    except Exception:
        pass


async def drain_due(redis) -> int:
    """Handle every deferred event whose morning has come. Leader-locked by the
    caller's loop; each event re-enters handle_event (idempotency keys already
    burned are fine — celebrate guards are separate)."""
    from app.database import AsyncSessionLocal
    if redis is None:
        return 0
    now = datetime.now(timezone.utc).timestamp()
    try:
        due = await redis.zrangebyscore(DEFER_ZSET, 0, now)
    except Exception:
        return 0
    n = 0
    for raw in due or []:
        try:
            await redis.zrem(DEFER_ZSET, raw)
            event = json.loads(raw if isinstance(raw, str) else raw.decode())
            event["_deferred"] = True
            async with AsyncSessionLocal() as db:
                # bypass the seen-key (already burned on first receipt)
                if event.get("type") in CELEBRATE:
                    conv = await _conversation_for_phone(db, event.get("customer_phone") or "")
                    if conv is None:
                        _log.warning("deferred event %s dropped — no conversation "
                                     "for %s", event.get("id"), event.get("customer_phone"))
                        continue
                    out = await _celebrate(db, redis, conv, event)
                    _log.info("deferred event %s → %s", event.get("id"), out)
                    n += 1
        except Exception as exc:
            _log.warning("deferred event failed: %s", exc)
    return n


async def deferred_loop(redis) -> None:
    """Runs for the process lifetime; only the leader drains (multi-worker)."""
    while True:
        try:
            await asyncio.sleep(60)
            if redis is None or not settings.hub_events_secret:
                continue
            if is_quiet_hours():
                continue
            got = await redis.set(LEADER_KEY, "1", nx=True, ex=55)
            if not got:
                continue
            await drain_due(redis)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            _log.warning("deferred loop tick failed: %s", exc)
