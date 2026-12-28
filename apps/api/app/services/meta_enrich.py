"""Backfill available Meta names, photos and channel profile fields.

Live enrichment (routers/meta_webhook) only fires when a contact messages, and
it was silently returning nothing until the Meta app was approved for
`pages_messaging`. So the inbox carries a backlog of anonymous Messenger /
Instagram / Facebook rows whose person has no display_name. This re-runs the
Profile API for those — retroactively naming + picturing them — so the operator
isn't staring at a wall of "Unknown".

Best-effort and bounded: a Profile API miss (privacy-restricted user, unknown
id) just leaves that row as-is; the existing batch limit caps requests. Named profiles missing their channel
metadata get one bounded attempt; inbound messages can refresh their fields.
"""
import logging

from sqlalchemy import select, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.person import Person, Identity
from app.services.meta_send import fetch_profile

_log = logging.getLogger("neema.meta")

# Identity channels that resolve via the Meta Profile API (PSID / IGSID).
_META_CHANNELS = ("messenger", "instagram", "facebook")


async def backfill_unknown_profiles(db: AsyncSession, limit: int = 50,
                                    retry_marked: bool = False) -> dict:
    """Enrich up to `limit` Meta contacts missing names or channel metadata. Contacts the Profile API
    returns nothing for are stamped raw_profile.no_profile=true so repeated runs
    ADVANCE through the backlog instead of re-hammering the same dead ids; pass
    retry_marked=True to try them again (e.g. right after App Review approval).
    Returns {attempted, enriched, marked, scanned}; commits once at the end."""
    missing_name = or_(Person.display_name.is_(None), Person.display_name == "")
    missing_channel_metadata = (Identity.raw_profile["contact_profile"].astext.is_(None)
                                & Identity.raw_profile["metadata_checked"].astext.is_(None))
    q = (
        select(Identity, Person)
        .join(Person, Person.id == Identity.person_id)
        .where(Identity.channel.in_(_META_CHANNELS))
        .where(or_(missing_name, missing_channel_metadata & Identity.raw_profile["no_profile"].astext.is_(None)))
        .where(Person.merged_into_id.is_(None))       # skip tombstoned duplicates
    )
    if not retry_marked:
        q = q.where(or_(                               # skip ids we already tried + missed
            Identity.raw_profile["no_profile"].astext.is_(None),
            Identity.raw_profile["no_profile"].astext != "true",
        ))
    rows = (await db.execute(
        q.order_by(missing_name.desc(), Identity.created_at.desc())         # newest (most likely to matter) first
        .limit(limit)
    )).all()

    attempted = enriched = marked = 0
    for ident, person in rows:
        attempted += 1
        prof = await fetch_profile(ident.external_id, ident.channel,
                                   page_id=(ident.raw_profile or {}).get("page_id"))
        name = (prof.get("name") or "").strip()
        pic = prof.get("profile_pic")
        if "profile_pic" in prof and (ident.raw_profile or {}).get("profile_pic") != pic:
            ident.raw_profile = {**(ident.raw_profile or {}), "profile_pic": pic}
        contact_fields = {key: prof[key] for key in ("name", "first_name", "last_name", "username", "locale")
                          if prof.get(key)}
        if contact_fields:
            raw = dict(ident.raw_profile or {})
            raw["contact_profile"] = {**(raw.get("contact_profile") or {}), **contact_fields}
            ident.raw_profile = raw
        if not name and not pic:
            # Profile API gave us nothing — mark it so the next run moves on.
            ident.raw_profile = {**(ident.raw_profile or {}), "no_profile": True}
            marked += 1
            continue
        if (ident.raw_profile or {}).get("no_profile"):
            # A retry succeeded (e.g. post-App-Review) — clear the dead-id mark.
            ident.raw_profile = {k: v for k, v in (ident.raw_profile or {}).items()
                                 if k != "no_profile"}
        if not contact_fields:
            ident.raw_profile = {**(ident.raw_profile or {}), "metadata_checked": True}
        if name:
            if not ident.display_name:
                ident.display_name = name[:200]
            # Recorded with its source; services/names decides and mirrors.
            from app.services import names as _names
            if await _names.record(db, person, name, by=_names.channel_source(ident.channel)) is None \
                    and not person.display_name:
                person.display_name = name[:200]
        enriched += 1

    if enriched or marked:
        await db.commit()
    _log.info("meta profile backfill: enriched %d, marked %d of %d nameless contact(s)",
              enriched, marked, attempted)
    return {"attempted": attempted, "enriched": enriched, "marked": marked, "scanned": len(rows)}


async def sweep_conversation_names(db: AsyncSession) -> int:
    """Name nameless Meta contacts from the page-level Conversations API — the
    participant list carries names for everyone who has messaged the page, and
    it works where the per-user Profile API 400s (recently-active-only). Applies
    the {PSID: name} map to every still-nameless identity+person. Commits; returns
    the number named. Best-effort — never raises."""
    from app.services.meta_send import fetch_conversation_names
    from app.core.config import settings
    try:
        names: dict = {}
        for pg in (list(settings.page_token_map().keys()) or [None]):
            names.update(await fetch_conversation_names(pg))
        if not names:
            return 0
        rows = (await db.execute(
            select(Identity, Person)
            .join(Person, Person.id == Identity.person_id)
            .where(Identity.channel.in_(_META_CHANNELS))
            .where(or_(Person.display_name.is_(None), Person.display_name == ""))
            .where(Person.merged_into_id.is_(None))
        )).all()
        named = 0
        for ident, person in rows:
            nm = names.get(str(ident.external_id))
            if not nm:
                continue
            if not ident.display_name:
                ident.display_name = nm[:200]
            from app.services import names as _names
            if await _names.record(db, person, nm, by=_names.channel_source(ident.channel)) is None \
                    and not person.display_name:
                person.display_name = nm[:200]
            rp = dict(ident.raw_profile or {})
            rp.pop("no_profile", None)
            ident.raw_profile = rp
            named += 1
        if named:
            await db.commit()
        return named
    except Exception:
        _log.warning("conversation-name sweep failed", exc_info=True)
        return 0
