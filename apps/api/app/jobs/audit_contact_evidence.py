"""Recover private contact evidence in bounded batches, dry-run by default.

The cursor permits bounded, resumable scans. Report only aggregate counts and
the cursor, without exposing raw chat content or contact details.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from uuid import UUID

from sqlalchemy import select

import app.main  # noqa: F401 — register ORM relationships for standalone execution
from app.database import AsyncSessionLocal
from app.models.conversation import Conversation
from app.models.person import Identifier, Identity, Person
from app.models.user import User
from app.services import reported_contact
from app.services.state_lock import lock_for_write


async def preview(db, *, limit: int = 100, after: UUID | None = None, message_limit: int = 200,
                  apply: bool = False) -> dict:
    query = select(Person).where(Person.merged_into_id.is_(None)).order_by(Person.id).limit(limit + 1)
    if after:
        query = query.where(Person.id > after)
    rows = list((await db.scalars(query)).all())
    batch = rows[:limit]
    totals = {"scanned": len(batch), "eligible": 0, "recoverable_phone": 0,
              "recoverable_email": 0, "assumed_phone": 0, "updated_profiles": 0}
    for person in batch:
        if apply:
            person = await lock_for_write(db, person)
            if person is None or person.merged_into_id:
                await db.commit()
                continue
        state = person.state or {}
        known = reported_contact.values(state)
        details = state.get("contact_details") or {}
        identifiers = (await db.scalars(select(Identifier).where(Identifier.person_id == person.id))).all()
        assumed = {i.value for i in identifiers if i.type == "phone" and (i.raw or {}).get("region_assumed")}
        totals["assumed_phone"] += bool(assumed)
        users = (await db.scalars(select(User).where(User.person_id == person.id))).all()
        canonical_phones = {i.value for i in identifiers if i.type == "phone" and i.value not in assumed}
        from app.core.whatsapp_recipient import recipient_phone
        if any((number := recipient_phone(u.phone)) and number not in assumed for u in users):
            canonical_phones.add("saved")
        wa = (await db.scalars(select(Identity).where(
            Identity.person_id == person.id, Identity.channel == "whatsapp"))).all()
        if any(recipient_phone(i.external_id) or recipient_phone(
                ((i.raw_profile or {}).get("contact_profile") or {}).get("phone")) for i in wa):
            canonical_phones.add("whatsapp")
        fields = set()
        if not (known.get("phone") or details.get("phone") or canonical_phones):
            fields.add("phone")
        if not (known.get("email") or details.get("email") or any(u.email for u in users)):
            fields.add("email")
        if not fields:
            if apply:
                await db.commit()
            continue
        conversations = (await db.scalars(select(Conversation).where(
            Conversation.person_id == person.id, Conversation.channel.in_(reported_contact.PRIVATE_CHANNELS)
        ))).all()
        if not conversations:
            if apply:
                await db.commit()
            continue
        totals["eligible"] += 1
        observations = await reported_contact.recent_observations(
            db, person.id, conversations, fields, state, limit=message_limit)
        for field in fields:
            totals[f"recoverable_{field}"] += field in observations
        if apply:
            if observations:
                person.state = reported_contact.merge_observations(state, observations)
                totals["updated_profiles"] += 1
            await db.commit()
    return {**totals, "mode": "apply" if apply else "preview", "message_limit": message_limit, "has_more": len(rows) > limit,
            "next_cursor": str(batch[-1].id) if len(rows) > limit else None}


async def main(args):
    async with AsyncSessionLocal() as db:
        print(json.dumps(await preview(db, limit=args.limit, after=args.after,
                                       message_limit=args.message_limit, apply=args.apply)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, choices=range(1, 501), default=100)
    parser.add_argument("--after", type=UUID)
    parser.add_argument("--message-limit", type=int, choices=range(1, 1001), default=200)
    parser.add_argument("--apply", action="store_true", help="Save missing unverified observations after review")
    asyncio.run(main(parser.parse_args()))
