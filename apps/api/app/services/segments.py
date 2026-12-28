"""WHO THE CUSTOMERS ARE, IN AGGREGATE — by market, language and channel.

Owner's directive (2026-11-09, Phase 4: "geographic / market aggregation");
audit (`CUSTOMER_INTELLIGENCE_AUDIT.md` §7): no endpoint or page aggregated
customers by country or language. This module does, from the records the
earlier slices made honest:

  · market  — the geography decision per customer (services/geography:
              confirmed residence → probable country → telephone country →
              the number); CONFIRMED means a person said or confirmed it
              (stated / operator), INFERRED means the number, the connection
              or a locale decided; UNKNOWN means nothing placed them;
  · language — `contact_preferences.language`, as the scribe reads it;
  · channel  — the channels the customer has written on (one customer counts
              once per channel).

Counts only: no handle, name or message text leaves this module.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from types import SimpleNamespace

from app.core.countries import name_for_iso
from app.services import geography as _geo

CONFIRMED_SOURCES = {"stated", "operator"}
LANGUAGE_NAMES = {"en": "English", "sw": "Swahili", "fr": "French", "pt": "Portuguese",
                  "hi": "Hindi", "ar": "Arabic", "am": "Amharic", "zh": "Chinese",
                  "es": "Spanish", "de": "German", "id": "Indonesian"}


def place(user, person_state: dict | None) -> dict:
    """{iso, name, basis} for one customer: basis is 'confirmed', 'inferred'
    or 'unknown'."""
    handle = getattr(user, "wa_id", None) or getattr(user, "phone", None)
    tel = _geo.telephone_country(handle) if handle else None
    d = _geo.decide(person_state, fallback_iso=(tel["iso"] if tel else None))
    iso = d.get("country_iso") or (getattr(user, "country_iso", None) or "").upper() or None
    if not iso:
        return {"iso": None, "name": None, "basis": "unknown"}
    by = d.get("by") if d.get("country_iso") else "profile"
    basis = "confirmed" if by in CONFIRMED_SOURCES else "inferred"
    return {"iso": iso, "name": name_for_iso(iso) or iso, "basis": basis}


def summarise(users, persons: dict, channels_by_user: dict | None = None,
              *, now: datetime | None = None) -> dict:
    """The aggregates for a list of live users. `persons` maps person id →
    state dict; `channels_by_user` maps user id → an iterable of channel
    names. Pure."""
    now = now or datetime.now(timezone.utc)
    by_country: dict = defaultdict(lambda: {"customers": 0, "confirmed": 0, "inferred": 0})
    by_language: dict = defaultdict(int)
    by_channel: dict = defaultdict(int)
    unknown_market = 0
    groups = defaultdict(list)
    for user in users:
        pid = getattr(user, "person_id", None)
        groups[("person", pid) if pid is not None else ("legacy", user.id)].append(user)
    total = len(groups)
    quality = {"multi_channel": 0, "named": 0, "email_known": 0,
               "phone_evidence": 0, "phone_conflicts": 0, "unlinked_profiles": 0}
    phones_by_group = {}
    from app.services.reported_contact import values
    from app.core.whatsapp_recipient import recipient_phone
    for key, group in groups.items():
        ps = persons.get(getattr(group[0], "person_id", None)) or {}
        placements = [place(user, ps) for user in group]
        known = {p["iso"]: p for p in placements if p["iso"]}
        p = next(iter(known.values())) if len(known) == 1 else {"iso": None, "basis": "unknown"}
        quality["unlinked_profiles"] += key[0] == "legacy"
        reported = values(ps)
        details = ps.get("contact_details") or {}
        numbers = {number for user in group for raw in getattr(user, "evidence_phones", ())
                   if (number := recipient_phone(raw))}
        for raw in (reported.get("phone"), details.get("phone")):
            if number := recipient_phone(raw):
                numbers.add(number)
        phones_by_group[key] = numbers
        quality["phone_evidence"] += bool(numbers)
        quality["email_known"] += bool(reported.get("email") or details.get("email")
                                       or any(getattr(user, "email", None) for user in group))
        quality["named"] += any(str(getattr(user, "name", "") or "").strip().lower() not in ("", "unknown")
                                for user in group)
        if p["iso"]:
            row = by_country[p["iso"]]
            row["customers"] += 1
            row[p["basis"]] += 1
            row["name"] = p["name"]
        else:
            unknown_market += 1
        lang = ((ps.get("contact_preferences") or {}).get("language")) if isinstance(ps, dict) else None
        by_language[(lang or "unknown").lower()] += 1
        channels = {ch for user in group for ch in (channels_by_user or {}).get(user.id, ())}
        quality["multi_channel"] += len(channels) > 1
        for ch in channels:
            by_channel[ch or "whatsapp"] += 1
    number_groups = defaultdict(set)
    for key, numbers in phones_by_group.items():
        for number in numbers:
            number_groups[number].add(key)
    quality["phone_conflicts"] = len({key for keys in number_groups.values() if len(keys) > 1 for key in keys})
    countries = sorted(({"iso": iso, **row} for iso, row in by_country.items()),
                       key=lambda r: (-r["customers"], r["iso"]))
    languages = sorted(({"code": code, "name": LANGUAGE_NAMES.get(code, code.upper() if code != "unknown" else "Unknown"),
                         "customers": n} for code, n in by_language.items()),
                       key=lambda r: (-r["customers"], r["code"]))
    channels = sorted(({"channel": ch, "customers": n} for ch, n in by_channel.items()),
                      key=lambda r: (-r["customers"], r["channel"]))
    return {
        "as_of": now.isoformat(timespec="seconds"),
        "customers": total,
        "countries": countries,
        "unknown_market": unknown_market,
        "confirmed_market": sum(r["confirmed"] for r in countries),
        "inferred_market": sum(r["inferred"] for r in countries),
        "languages": languages,
        "channels": channels,
        "quality": quality,
        "basis": {
            "market": "the geography decision per customer (confirmed residence → stated country → "
                      "telephone country → the number); confirmed = said or confirmed by a person, "
                      "inferred = the number, the connection or a profile locale",
            "language": "the language the customer writes in, as the scribe reads it",
            "channel": "a customer counts once per channel they have written on",
        },
    }


async def report(db) -> dict:
    """One active person across all channels, plus legacy unlinked user records."""
    from sqlalchemy import select
    from app.models.conversation import Conversation
    from app.models.person import Person, Identity, Identifier
    from app.models.user import User
    from app.core.whatsapp_recipient import recipient_phone
    person_rows = {p.id: p for p in (await db.scalars(select(Person).where(
        Person.merged_into_id.is_(None)))).all()}
    people = {pid: p.state or {} for pid, p in person_rows.items()}
    users = (await db.scalars(select(User))).all()
    live = [u for u in users if not (u.state or {}).get("merged_into")
            and (u.person_id is None or u.person_id in people)]
    identities = (await db.scalars(select(Identity))).all()
    handles_by_person = defaultdict(list)
    for ident in identities:
        if ident.person_id in people:
            handles_by_person[ident.person_id].append(ident)
    identifiers = (await db.scalars(select(Identifier).where(Identifier.type == "phone"))).all()
    evidence_by_person = defaultdict(set)
    assumed_by_person = defaultdict(set)
    for identifier in identifiers:
        if identifier.person_id not in people:
            continue
        if number := recipient_phone(identifier.value):
            if (identifier.raw or {}).get("region_assumed"):
                assumed_by_person[identifier.person_id].add(number)
            else:
                evidence_by_person[identifier.person_id].add(number)
    by_wa, by_person = defaultdict(set), defaultdict(set)
    for wa, pid, channel in (await db.execute(
        select(Conversation.wa_id, Conversation.person_id, Conversation.channel))).all():
        if wa and pid is None:
            by_wa[wa].add(channel or "whatsapp")
        if pid is not None:
            by_person[pid].add(channel or "whatsapp")
    # Multiple legacy user rows are grouped by person. Add one identity-backed
    # representative for customers without a CRM user row (e.g. Meta-only).
    profiles = []
    channels = {}
    represented = {u.person_id for u in live}
    for pid in ((handles_by_person.keys() | by_person.keys()) & people.keys()) - represented:
        live.append(SimpleNamespace(id=pid, person_id=pid, wa_id=None, phone=None,
                                    name=person_rows[pid].display_name, email=None, country_iso=None))
    for u in live:
        pid = u.person_id
        identities_for_person = handles_by_person.get(pid, [])
        linked_phones = {number for i in identities_for_person if i.channel == "whatsapp"
                         if (number := recipient_phone(i.external_id) or recipient_phone(
                             ((i.raw_profile or {}).get("contact_profile") or {}).get("phone")))}
        phone = next(iter(linked_phones)) if len(linked_phones) == 1 else None
        channel_set = by_person.get(pid, set()) | by_wa.get(u.wa_id, set())
        if pid is None and channel_set == {"whatsapp"}:
            phone = recipient_phone(u.wa_id)
        saved = recipient_phone(u.phone)
        known = linked_phones | evidence_by_person.get(pid, set()) | ({phone} if phone else set())
        if saved and saved not in assumed_by_person.get(pid, set()) and str(u.phone).startswith("+"):
            known.add(saved)
        profiles.append(SimpleNamespace(id=u.id, person_id=pid, wa_id=phone, phone=phone,
                                        country_iso=u.country_iso, name=(person_rows[pid].display_name
                                                                         if pid in person_rows else None) or u.name,
                                        email=u.email, evidence_phones=known))
        channels[u.id] = channel_set
    return summarise(profiles, people, channels)
