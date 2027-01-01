"""Identity resolution — the seam between a channel handle and the human.

`resolve_or_create_person` is the single find-or-create for an `(channel,
external_id)` identity and its backing `person`. Today the only channel is
`whatsapp` (external_id == wa_id), so this is a thin, deterministic mapping that
mirrors the backfill: one wa_id ⇒ one person ⇒ one `(whatsapp, wa_id)` identity.

It exists now (rather than when Messenger lands) so that every row created after
the spine migration is stamped with a `person_id` — the backfill covered history,
this covers the future. Nothing reads `person_id` for behaviour yet; keeping it
populated is what makes the later query-layer cutover safe.

Callers own the transaction (this only flushes). The create is guarded by a
SAVEPOINT so a rare concurrent insert that wins `UNIQUE(channel, external_id)`
never poisons the caller's transaction — we just adopt the winner.
"""
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import DEFAULT_REGION, to_e164
from app.models.person import Person, Identity

_log = logging.getLogger("neema.identity")

WHATSAPP = "whatsapp"
_META_SIBLINGS = ("messenger", "facebook")
# Channels keyed on the bare phone number: an SMS from 2547… and the WhatsApp
# chat with 2547… are the same human — adopt, don't mint a second person.
_PHONE_SIBLINGS = ("whatsapp", "sms")


async def _select_identity(db: AsyncSession, channel: str, external_id: str) -> Identity | None:
    return (await db.execute(
        select(Identity).where(
            Identity.channel == channel,
            Identity.external_id == external_id,
        )
    )).scalar_one_or_none()


async def resolve_or_create_person(
    db: AsyncSession,
    channel: str,
    external_id: str,
    *,
    display_name: str | None = None,
    raw_profile: dict | None = None,
    source: str | None = None,
    confidence: str | None = None,
    name_source: str | None = None,
) -> Identity:
    """Find-or-create the identity and record the channel's name on the person.

    The name the channel shows (a WhatsApp profile, a Facebook name, a comment
    author) is recorded through services/names WITH its source, which decides
    the canonical name and mirrors it where every screen reads (owner,
    2026-11-09: "John 14:14"). `name_source` overrides the source when the
    name did not come from this channel's own profile."""
    ident = await _resolve_or_create_person(
        db, channel, external_id, display_name=display_name, raw_profile=raw_profile,
        source=source, confidence=confidence)
    if channel == WHATSAPP and source == "whatsapp_inbound":
        from app.services import purchase_link
        try:
            async with db.begin_nested():
                await purchase_link.on_whatsapp(db, ident)
        except Exception:
            _log.exception("Could not reconsider purchase-linked WhatsApp identity")
    if display_name and ident is not None and ident.person_id is not None:
        from app.services import names as _names
        person = await db.get(Person, ident.person_id)
        await _names.record(db, person, display_name,
                            by=(name_source or _names.channel_source(channel)))
    return ident


async def _resolve_or_create_person(
    db: AsyncSession,
    channel: str,
    external_id: str,
    *,
    display_name: str | None = None,
    raw_profile: dict | None = None,
    source: str | None = None,
    confidence: str | None = None,
) -> Identity:
    """Find-or-create the identity for `(channel, external_id)` and its person.

    Returns the `Identity` (with `.person_id` populated). Idempotent: a second
    call with the same handle returns the same identity/person. If the identity
    exists, an empty `display_name` is enriched from the passed one but the
    person link is never changed here (linking/merging is a separate, audited op).
    """
    external_id = (external_id or "").strip()
    if not external_id:
        raise ValueError("external_id is required to resolve an identity")

    ident = await _select_identity(db, channel, external_id)
    if ident is not None:
        # Enrich in place on a return visit. The inbox reads Person.display_name
        # and the avatar reads Identity.raw_profile.profile_pic, so a late name /
        # photo (e.g. the Meta Profile API only started answering once the app was
        # approved) must land on BOTH — otherwise the contact stays "Unknown"
        # forever despite the identity now knowing its name.
        if display_name and (not ident.display_name or (raw_profile or {}).get("contact_profile", {}).get("name")):
            ident.display_name = display_name[:200]
        stored = dict(ident.raw_profile or {})
        incoming = raw_profile or {}
        new_page = incoming.get("page_id")
        if new_page and stored.get("page_id") != str(new_page):
            # Do not carry a cached portrait across a change of owning Page.
            if stored.get("page_id"):
                stored.pop("profile_pic", None)
                stored["page_conflict"] = True
            stored["page_id"] = str(new_page)
        if "profile_pic" in incoming:
            # Explicit null means removed. An unavailable profile omits the key.
            stored["profile_pic"] = incoming["profile_pic"]
        if incoming.get("contact_profile"):
            stored["contact_profile"] = {**(stored.get("contact_profile") or {}), **incoming["contact_profile"]}
        if stored != (ident.raw_profile or {}):
            ident.raw_profile = stored
        if display_name:
            person = await db.get(Person, ident.person_id)
            if person is not None and not person.display_name:
                person.display_name = display_name[:200]
        return ident

    # Meta page-scoped IDs are the SAME account across surfaces: the id that
    # commented on the page's post (facebook) and the id that DMs the page
    # (messenger) arrive on different channels but with an identical
    # external_id. Adopt the sibling's person instead of minting a new one —
    # otherwise the commenter and the DM sender become two customers (the
    # Meshack split: name, location, and source post scattered over two people).
    adopt = None
    if channel in _META_SIBLINGS:
        sibling_pool = [c for c in _META_SIBLINGS if c != channel]
    elif channel == "sms":
        # One direction only: an SMS adopts its WhatsApp sibling's person, but
        # the high-volume WhatsApp path never pays an adopt query for the rare
        # sms case (an sms-first contact who later WhatsApps can be merged).
        sibling_pool = ["whatsapp"]
    else:
        sibling_pool = None
    if sibling_pool:
        adopt = (await db.execute(
            select(Identity).where(
                Identity.external_id == external_id,
                Identity.channel.in_(sibling_pool),
            ).limit(1)
        )).scalars().first()
        if adopt and channel in _META_SIBLINGS:
            page = (raw_profile or {}).get("page_id")
            sibling_page = (adopt.raw_profile or {}).get("page_id")
            if page and sibling_page and str(page) != str(sibling_page):
                adopt = None

    try:
        async with db.begin_nested():          # SAVEPOINT — isolates the unique race
            if adopt is not None:
                person_id = adopt.person_id
                person = await db.get(Person, person_id)
                if person is not None and display_name and not person.display_name:
                    person.display_name = display_name[:200]
            else:
                person = Person(display_name=display_name[:200] if display_name else None)
                db.add(person)
                await db.flush()                # assign person.id
                person_id = person.id
            ident = Identity(
                person_id=person_id,
                channel=channel,
                external_id=external_id,
                display_name=display_name[:200] if display_name else None,
                raw_profile=raw_profile or {},
                source=source,
                confidence=confidence,
            )
            db.add(ident)
            await db.flush()                    # may raise IntegrityError on the unique
        return ident
    except IntegrityError:
        # A concurrent caller created the same identity first; adopt it. The
        # SAVEPOINT rollback already discarded our orphan person + identity.
        ident = await _select_identity(db, channel, external_id)
        if ident is None:                       # not the unique we guarded against — re-raise
            raise
        return ident


async def resolve_person_id_for_wa_id(
    db: AsyncSession,
    wa_id: str,
    *,
    display_name: str | None = None,
    source: str = "whatsapp",
) -> "uuid.UUID | None":  # noqa: F821  (uuid only needed as a type hint)
    """Convenience: the person_id behind a WhatsApp wa_id, creating the
    person/identity on first sight. Returns None for an empty wa_id — or for an
    id that cannot be a phone (a 16-17 digit Meta PSID/IGSID leaked into a
    WhatsApp path): minting a (whatsapp, <meta-id>) identity here is what created
    the phantom "WhatsApp" contacts in the CRM, so for a non-phone we only ADOPT
    an existing identity's person (any channel), never create."""
    from app.core.phone import is_plausible_phone

    wa_id = (wa_id or "").lstrip("+").strip()
    if not wa_id:
        return None
    if not is_plausible_phone(wa_id):
        existing = (await db.execute(
            select(Identity).where(Identity.external_id == wa_id)
            .order_by(Identity.created_at)
        )).scalars().first()
        return existing.person_id if existing is not None else None
    ident = await resolve_or_create_person(
        db, WHATSAPP, wa_id,
        display_name=display_name, source=source, confidence="deterministic",
    )
    return ident.person_id


# ── Proof of life: a WhatsApp handle the phone library can't validate ─────────

def whatsapp_profile_phone(identities) -> str | None:
    """Read a phone Meta provided on a linked WhatsApp profile or phone identity."""
    from app.core.whatsapp_recipient import recipient_phone

    for ident in identities or ():
        if ident.channel == WHATSAPP:
            profile = (getattr(ident, "raw_profile", None) or {}).get("contact_profile") or {}
            if phone := recipient_phone(profile.get("phone")) or recipient_phone(ident.external_id):
                return phone
    return None


async def whatsapp_handle_proven(db: AsyncSession, handle: str | None) -> bool:
    """Proof of life for `to_e164(..., proven=True)`: WhatsApp itself delivered
    at least one inbound message from exactly this handle. A users/identities row
    alone is not proof — operators, imports and the old phantom bug created
    those — and a Meta PSID never has WhatsApp traffic, so it can never pass."""
    from app.models.message import Message, MsgDirection
    h = (handle or "").strip().lstrip("+")
    if not h.isdigit():
        return False
    return (await db.execute(
        select(Message.id).where(
            Message.wa_id == h,
            Message.channel == WHATSAPP,
            Message.direction == MsgDirection.inbound,
        ).limit(1)
    )).first() is not None


async def to_e164_with_proof(db: AsyncSession, raw: str | None,
                             region: str = DEFAULT_REGION) -> str | None:
    """`to_e164`, and when the library rejects a digits-only string WhatsApp has
    delivered messages from (CI/CM pre-renumbering, BJ 2024, unknown KE ranges),
    that handle as-is. The query only runs on a rejection, so a number the
    library knows costs nothing extra."""
    e = to_e164(raw, region)
    if e is None and await whatsapp_handle_proven(db, raw):
        e = to_e164(raw, region, proven=True)
    return e


# ── Cross-channel bridge: WhatsApp arrival via a social deep link ────────────
import json  # noqa: E402
import re    # noqa: E402

# Matches the ref minted by whatsapp_checkout_link (6 hex chars), e.g. "(ref 9F2A7C)".
_WAREF_RE = re.compile(r"\bref[:#\s]*([0-9A-Fa-f]{6})\b", re.IGNORECASE)


async def _build_cart_from_ref(db: AsyncSession, wa_id: str, items: list) -> bool:
    """Seed this WhatsApp customer's cart with the line(s) they already agreed to
    on Messenger/IG — real hub lines (product id, variant SKU, hub price) carried
    by the ref, NOT order details re-parsed from their opening text. Never
    clobbers a cart they've already started. Best-effort; never raises."""
    if not items:
        return False
    try:
        from app.agent import cart as cartmod
        cart = await cartmod.get_cart(db, wa_id)
        if cart.get("items"):
            return False                       # they already have a cart — leave it
        cart["items"] = items
        await cartmod.save_cart(db, wa_id, cart)   # commits
        _log.info("waref: seeded cart for %s with %d line(s)", wa_id, len(items))
        return True
    except Exception:
        return False


async def reconcile_waref(db: AsyncSession, redis, wa_id: str, text: str) -> bool:
    """When a WhatsApp buyer arrives via a wa.me deep link we generated inside
    their Messenger/IG DM, its `ref` token ties them back to that social contact.
    Clicking our unique link is a strong, self-asserted signal, so we MERGE the two
    persons (phone-anchored WhatsApp person stays primary) and stamp the source for
    attribution. One-shot — the ref is consumed. Best-effort; never raises. Returns
    True if a link was made."""
    if not text or redis is None:
        return False
    m = _WAREF_RE.search(text)
    if not m:
        return False
    key = f"waref:{m.group(1).upper()}"
    try:
        raw = await redis.get(key)
    except Exception:
        return False
    if not raw:
        return False

    async def _consume():
        try:
            await redis.delete(key)
        except Exception:
            pass

    try:
        data = json.loads(raw)
    except Exception:
        data = {}

    if not isinstance(data, dict):
        return False
    # Scoped navigation links are shareable. An exact private offer may only
    # restore a cart for an independently established, already-linked person.
    scope = data.get("scope")
    if scope is not None:
        if scope != "selected_offer":
            return False
        channel, ext = data.get("channel"), str(data.get("external_id") or "")
        if not channel or not ext:
            return False
        social = await _select_identity(db, channel, ext)
        wa_person_id = await resolve_person_id_for_wa_id(db, wa_id)
        if social is not None and wa_person_id is not None and social.person_id == wa_person_id:
            if await _build_cart_from_ref(db, wa_id, data.get("items") or []):
                await _consume()
        return False

    # Unscoped legacy references retain their historical behaviour until expiry.
    # Build the CART first — independent of the identity merge below, so a
    # returning (already-linked) customer still arrives with their order ready.
    # This is what makes the handover a real order pushed to the hub, rather
    # than order details typed into a WhatsApp message.
    await _build_cart_from_ref(db, wa_id, data.get("items") or [])

    channel, ext = data.get("channel"), str(data.get("external_id") or "")
    if not channel or not ext:
        await _consume()
        return False

    social = await _select_identity(db, channel, ext)
    wa_person_id = await resolve_person_id_for_wa_id(db, wa_id)
    if social is None or wa_person_id is None or social.person_id == wa_person_id:
        await _consume()                       # nothing to link (or already same person)
        return False

    # Stamp the attribution source on the WhatsApp person, then merge the social
    # person into it (reversible; identities move onto the phone-anchored person).
    wa_person = await db.get(Person, wa_person_id)
    if wa_person is not None:
        state = dict(wa_person.state or {})
        state.setdefault("lead_source", channel)
        src = (social.raw_profile or {}).get("source_post")
        if src:
            state["source_post"] = src
        wa_person.state = state

    from app.services.merge import merge_persons
    try:
        await merge_persons(db, primary_person_id=wa_person_id,
                            secondary_person_id=social.person_id,
                            primary_wa_id=(wa_id or "").lstrip("+"))
        await db.commit()
    except Exception:
        await db.rollback()
        return False
    await _consume()
    # The handoff explains ITSELF: a note into the WhatsApp thread telling the
    # team (and the record) what this ref meant — where they came from, what
    # they were buying, and their last words on the social side. Best-effort.
    try:
        await _handoff_note(db, wa_id, m.group(1).upper(), data)
    except Exception:
        pass
    return True


async def _handoff_note(db: AsyncSession, wa_id: str, ref: str, data: dict) -> None:
    from sqlalchemy import select as _sel
    from app.models.conversation import Conversation
    from app.models.message import Message, MsgDirection, MsgSender
    conv = (await db.execute(_sel(Conversation).where(
        Conversation.wa_id == wa_id))).scalar_one_or_none()
    if conv is None:
        return
    channel = data.get("channel") or "social"
    ext = data.get("external_id") or ""
    lines = [f"🔗 Handoff — arrived from {channel} via ref {ref}."]
    if data.get("product"):
        lines.append(f"Product they were on: {data['product']}")
    items = data.get("items") or []
    if items:
        lines.append("Cart seeded: " + ", ".join(
            f"{i.get('name') or i.get('product_name') or 'item'} ×{i.get('qty') or i.get('quantity') or 1}"
            for i in items[:5]))
    if ext:
        last = (await db.execute(_sel(Message).where(
            Message.channel == channel, Message.external_id == ext,
            Message.direction == MsgDirection.inbound)
            .order_by(Message.created_at.desc()).limit(2))).scalars().all()
        for msg in reversed(last):
            if (msg.text or "").strip():
                lines.append(f"They said on {channel}: “{msg.text.strip()[:140]}”")
    db.add(Message(
        channel=conv.channel, wa_id=conv.wa_id, external_id=None,
        person_id=conv.person_id, conversation_id=conv.id,
        direction=MsgDirection.outbound, sender=MsgSender.human_agent,
        text="\n".join(lines), media_type="note",
    ))
    await db.commit()
