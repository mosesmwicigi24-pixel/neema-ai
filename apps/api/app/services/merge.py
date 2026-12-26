"""Real, reversible person-level merge.

Today's `merge_customers` was cosmetic — it copied scalar fields and stashed a
`merged_ids` list, re-pointing nothing. This makes a merge *real*: the merge unit
is the `person`, and merging moves the secondary's **identities** (the source of
truth) onto the primary, then refreshes the denormalized `person_id` cache on the
wa_id-keyed tables to match. Every move is written to `person_merges` so it can
be undone exactly.

Precision over recall (docs/MULTICHANNEL_IDENTITY_PLAN.md): this is only ever
invoked by an operator's explicit confirm or a deterministic key — never an
automatic weak-signal merge.
"""
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update, or_, case, func, cast, Text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.dialects.postgresql import array

from app.models.person import Person, Identity, Identifier, PersonMerge
from app.models.user import User
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.models.customer_history import CustomerHistory

# The wa_id-keyed tables whose person_id is a denormalized cache of
# identity.person_id (World A / whatsapp today).
_WA_MODELS = [User, Conversation, Message, OrderEvent, CustomerHistory]


async def _move_social_thread(db, identity, source, target):
    conditions = (Conversation.channel == identity.channel, Conversation.external_id == identity.external_id)
    chats = select(Conversation.id).where(*conditions)
    await db.execute(update(Conversation).where(*conditions, Conversation.person_id == source)
                     .values(person_id=target))
    metadata = case(
        (Message.raw_meta["staff_payment_link"]["person"].astext == str(source),
         func.jsonb_set(Message.raw_meta, array(["staff_payment_link", "person"], type_=Text),
                        func.to_jsonb(cast(str(target), Text)))),
        else_=Message.raw_meta,
    )
    await db.execute(update(Message).where(
        Message.person_id == source,
        or_((Message.channel == identity.channel) & (Message.external_id == identity.external_id),
            Message.conversation_id.in_(chats)),
    ).values(person_id=target, raw_meta=metadata))


async def merge_persons(
    db: AsyncSession,
    primary_person_id: uuid.UUID,
    secondary_person_id: uuid.UUID,
    *,
    performed_by: uuid.UUID | None = None,
    primary_wa_id: str | None = None,
    secondary_wa_id: str | None = None,
    purchase: dict | None = None,
) -> PersonMerge:
    """Move every identity on `secondary` onto `primary`, refresh the
    denormalized person_id cache for the moved wa_ids, tombstone the secondary
    person, and write a reversible audit row (returned). Caller owns the commit.
    """
    if primary_person_id == secondary_person_id:
        raise ValueError("cannot merge a person into itself")

    idents = (await db.execute(
        select(Identity).where(Identity.person_id == secondary_person_id)
    )).scalars().all()
    moved_identity_ids = [str(i.id) for i in idents]
    # Only whatsapp external_ids index the denormalized wa_id tables today.
    moved_external_ids = [i.external_id for i in idents if i.channel == "whatsapp"]

    identifiers = (await db.execute(
        select(Identifier).where(Identifier.person_id == secondary_person_id)
    )).scalars().all()
    moved_identifier_ids = [str(i.id) for i in identifiers]

    # 1. Move the identities + identifiers (everything the secondary owned).
    for i in idents:
        i.person_id = primary_person_id
    for idf in identifiers:
        idf.person_id = primary_person_id

    # 2. Refresh the denormalized person_id cache for those wa_ids.
    if moved_external_ids:
        for model in _WA_MODELS:
            await db.execute(
                update(model)
                .where(model.wa_id.in_(moved_external_ids))
                .values(person_id=primary_person_id)
            )

    # 2b. Meta rows are keyed by (channel, external_id) and carry a denormalized
    #     person_id too — repoint the moved identities' conversations + messages
    #     so the inbox resolves them to the surviving person, not the tombstone.
    for i in idents:
        if i.channel == "whatsapp":
            continue
        await _move_social_thread(db, i, secondary_person_id, primary_person_id)

    # Purchase links retain the original profile and its provenance for undo.
    # Orders and CRM shims are owned by person even when their channel has no wa_id.
    purchase_moves = {}
    if purchase is not None:
        for model in (OrderEvent, User):
            moved = (await db.execute(update(model).where(
                model.person_id == secondary_person_id
            ).values(person_id=primary_person_id).returning(model.id))).scalars().all()
            purchase_moves[model.__tablename__] = [str(key) for key in moved]

    # 3. Carry the secondary's conversation knowledge onto the primary — the
    #    Messenger-side memory (facts, location, lead source) must survive the
    #    merge so WhatsApp turns continue where Messenger left off.
    secondary = await db.get(Person, secondary_person_id)
    primary = await db.get(Person, primary_person_id)
    if purchase is None and secondary is not None and primary is not None:
        from sqlalchemy.orm.attributes import flag_modified
        s, pst = (secondary.state or {}), dict(primary.state or {})
        sf, pf = (s.get("agent_memory") or []), (pst.get("agent_memory") or [])
        merged_facts = pf + [f for f in sf if f not in pf]
        if merged_facts:
            pst["agent_memory"] = merged_facts[-20:]
        for k in ("location", "lead_source", "source_post"):
            if s.get(k) and not pst.get(k):
                pst[k] = s[k]
        # An in-progress CART must survive too: a Messenger buyer who moves to
        # WhatsApp mid-order would otherwise lose everything they'd picked. Only
        # when the primary hasn't started their own cart — never clobber that.
        s_items = ((s.get("agent_cart") or {}).get("items")) or []
        p_items = ((pst.get("agent_cart") or {}).get("items")) or []
        if s_items and not p_items:
            pst["agent_cart"] = s["agent_cart"]
        # MEASUREMENTS must survive a merge — sizes given on Messenger are the
        # sizes on WhatsApp. Only when the primary has none; never clobber.
        if s.get("measurements") and not pst.get("measurements"):
            pst["measurements"] = s["measurements"]
        # Who they are + where they came from: fill-if-missing, never overwrite.
        # Profile merges PER-KEY (primary's role + secondary's organization must
        # both survive), matching the writer's per-key semantics.
        if s.get("profile"):
            merged_prof = {**s["profile"], **(pst.get("profile") or {})}
            if merged_prof != (pst.get("profile") or {}):
                pst["profile"] = merged_prof
        for _k in ("lead_source", "ad_ref"):
            if s.get(_k) and not pst.get(_k):
                pst[_k] = s[_k]
        # GEOGRAPHY carries attribute by attribute with its provenance: a
        # reading the primary lacks is taken, a stronger one replaces a weaker
        # one, and the history keeps both (services/geography).
        from app.services import geography as _geo
        pst, _ = _geo.carry_on_merge(pst, s)
        # CONTACT PREFERENCES: an opt-out on EITHER side is an opt-out of the
        # merged person (the safer reading); the language fills when missing.
        s_pref, p_pref = (s.get("contact_preferences") or {}), dict(pst.get("contact_preferences") or {})
        if s_pref:
            if s_pref.get("opt_out") and not p_pref.get("opt_out"):
                p_pref["opt_out"] = s_pref["opt_out"]      # {at, channel, said}
            if s_pref.get("language") and not p_pref.get("language"):
                p_pref["language"] = s_pref["language"]
            if p_pref != (pst.get("contact_preferences") or {}):
                pst["contact_preferences"] = p_pref
        # CUSTOMER STATE (needs time, consulting…) fills when the primary has none.
        if s.get("customer_state") and not pst.get("customer_state"):
            pst["customer_state"] = s["customer_state"]
        primary.state = pst
        flag_modified(primary, "state")
        # PARISH affiliation carries too: the institution follows the person.
        if getattr(secondary, "parish_id", None) and not getattr(primary, "parish_id", None):
            primary.parish_id = secondary.parish_id

    # CRM NOTES (incl. call-transcription summaries) live on the USER rows, and the
    # secondary's user is hidden from the CRM after a merge — carry its notes onto
    # the primary's user so nothing an operator (or a call summary) wrote is lost.
    if purchase is None:
        await _carry_notes(db, primary_person_id, secondary_person_id)

    # 4. Tombstone the secondary person (kept, never deleted → reversible).
    if secondary is not None:
        secondary.merged_into_id = primary_person_id
        secondary.merged_at = datetime.now(timezone.utc)

    audit = PersonMerge(
        primary_person_id=primary_person_id,
        secondary_person_id=secondary_person_id,
        moved_identity_ids=moved_identity_ids,
        moved_identifier_ids=moved_identifier_ids,
        moved_external_ids=moved_external_ids,
        primary_wa_id=primary_wa_id,
        secondary_wa_id=secondary_wa_id,
        performed_by=performed_by,
    )
    db.add(audit)
    await db.flush()
    if purchase is not None:
        secondary.state = {**(secondary.state or {}), "purchase_link": {
            **purchase, "merge_id": str(audit.id), "moves": purchase_moves,
        }}
        await db.flush()
    return audit


async def _carry_notes(db, primary_person_id, secondary_person_id):
    try:
        from app.models.user import User as _User
        sec_users = (await db.execute(select(_User).where(
            _User.person_id == secondary_person_id))).scalars().all()
        pri_user = (await db.execute(select(_User).where(
            _User.person_id == primary_person_id))).scalars().first()
        if pri_user is not None:
            from sqlalchemy.orm.attributes import flag_modified as _fm
            pstate = dict(pri_user.state or {})
            existing = (pstate.get("crm_notes") or "").strip()
            for su in sec_users:
                extra = ((su.state or {}).get("crm_notes") or "").strip()
                if extra and extra not in existing:
                    existing = f"{existing}\n\n{extra}".strip() if existing else extra
            if existing != (pstate.get("crm_notes") or "").strip():
                pstate["crm_notes"] = existing
                pri_user.state = pstate
                _fm(pri_user, "state")
    except Exception:
        pass   # notes carry is best-effort — never block the merge



async def unmerge(
    db: AsyncSession,
    audit: PersonMerge,
    *,
    undone_by: uuid.UUID | None = None,
) -> None:
    """Reverse a `person_merges` row exactly: move the recorded identities back
    to the secondary person, restore the denormalized cache for those wa_ids,
    clear the secondary's tombstone, and stamp the audit undone. Caller commits.
    """
    if audit.undone_at is not None:
        raise ValueError("this merge has already been undone")

    ident_ids = [uuid.UUID(x) for x in (audit.moved_identity_ids or [])]
    if ident_ids:
        moved = (await db.execute(select(Identity).where(Identity.id.in_(ident_ids)))).scalars().all()
        if any(i.person_id != audit.primary_person_id for i in moved):
            raise ValueError("A later merge must be undone first")
        for ident in moved:
            if ident.channel != "whatsapp":
                await _move_social_thread(db, ident, audit.primary_person_id, audit.secondary_person_id)
        await db.execute(
            update(Identity)
            .where(Identity.id.in_(ident_ids))
            .values(person_id=audit.secondary_person_id)
        )

    idf_ids = [uuid.UUID(x) for x in (audit.moved_identifier_ids or [])]
    if idf_ids:
        await db.execute(
            update(Identifier)
            .where(Identifier.id.in_(idf_ids))
            .values(person_id=audit.secondary_person_id)
        )

    if audit.moved_external_ids:
        for model in _WA_MODELS:
            await db.execute(
                update(model)
                .where(model.wa_id.in_(audit.moved_external_ids))
                .values(person_id=audit.secondary_person_id)
            )

    secondary = await db.get(Person, audit.secondary_person_id)
    if secondary is not None:
        link = (secondary.state or {}).get("purchase_link") or {}
        if link.get("merge_id") == str(audit.id):
            moves = link.get("moves") or {}
            for model in (OrderEvent, User):
                ids = moves.get(model.__tablename__) or []
                if model is User:
                    ids = [uuid.UUID(key) for key in ids]
                if ids:
                    await db.execute(update(model).where(
                        model.id.in_(ids), model.person_id == audit.primary_person_id,
                    ).values(person_id=audit.secondary_person_id))
            # Orders placed after linking still belong to their originating
            # conversation when an operator separates the accounts again.
            for ident in moved if ident_ids else []:
                if ident.channel != "whatsapp":
                    await db.execute(update(OrderEvent).where(
                        OrderEvent.person_id == audit.primary_person_id,
                        OrderEvent.channel == ident.channel,
                        OrderEvent.state["checkout"]["origin_handle"].astext == ident.external_id,
                    ).values(person_id=audit.secondary_person_id))
            # A later event must not recreate an explicitly undone purchase link.
            secondary.state = {**secondary.state, "purchase_link": {**link, "undone": True}}
        secondary.merged_into_id = None
        secondary.merged_at = None

    audit.undone_at = datetime.now(timezone.utc)
    audit.undone_by = undone_by
    await db.flush()


async def latest_active_merge(
    db: AsyncSession,
    primary_wa_id: str,
    secondary_wa_id: str,
) -> PersonMerge | None:
    """The most recent not-yet-undone merge of `secondary_wa_id` into
    `primary_wa_id`, or None."""
    return (await db.execute(
        select(PersonMerge)
        .where(
            PersonMerge.primary_wa_id == primary_wa_id,
            PersonMerge.secondary_wa_id == secondary_wa_id,
            PersonMerge.undone_at.is_(None),
        )
        .order_by(PersonMerge.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()
