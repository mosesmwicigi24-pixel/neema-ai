"""Reconcile a verified private contact with Hub outside the reply path."""
import asyncio
import logging
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.database import AsyncSessionLocal
from app.models.person import Identity, Person
from app.services import names
from app.services.identity import whatsapp_handle_proven
from app.services.purchase_history import phone_key
from app.services.state_lock import lock_for_write

KEY = "hub_contact_sync"
PRIVATE_CHANNELS = ("whatsapp", "messenger", "instagram")
REVIEW = ("needs_phone", "multiple_numbers", "shared_phone", "verify_name",
          "inactive_contact", "linked_phone_changed", "confirmation_expired", "unavailable", "name_changed")
_log = logging.getLogger(__name__)


def enabled() -> bool:
    return len(settings.hub_contact_sync_key) >= 32


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _set(person: Person, **change) -> None:
    state = person.state or {}
    person.state = {**state, KEY: {**(state.get(KEY) or {}), **change}}


def _fold(text: str) -> str:
    return " ".join(re.findall(r"[^\W\d_]+", text.casefold()))


async def _verified_numbers(db, person_id) -> list[str]:
    handles = (await db.scalars(select(Identity.external_id).where(
        Identity.person_id == person_id, Identity.channel == "whatsapp"
    ))).all()
    numbers = set()
    for handle in handles:
        number = phone_key(handle, proven=True)
        if number and await whatsapp_handle_proven(db, handle):
            numbers.add(f"+{number}")
    return sorted(numbers)


async def observe(db, person_id, *, channel: str, stated_name: str = "",
                  words: tuple = (), public: bool = False, retry: bool = False,
                  require_current_words: bool = False):
    """Persist the candidate with the profile edit. A platform name alone cannot sync."""
    if not enabled() or public or channel not in PRIVATE_CHANNELS or not person_id:
        return
    person = await lock_for_write(db, await db.get(Person, person_id))
    if person is None or person.merged_into_id:
        return
    state = person.state or {}
    previous = state.get(KEY) or {}
    reading = names.decide(state) or {}
    name = reading.get("value") or ""
    if not names.is_personal(name):
        return
    known = reading.get("level") == "confirmed" or previous.get("name") == name
    said = _fold(stated_name)
    current_words = " " + " ".join(_fold(str(word)) for word in words) + " "
    supported = said and _fold(name) == said and f" {said} " in current_words
    if not supported and (require_current_words or not known):
        return
    phones = await _verified_numbers(db, person.id)
    phone = phones[0] if len(phones) == 1 else None
    if not retry and previous.get("name") == name and previous.get("phone") == phone:
        return
    status = "pending" if phone else "multiple_numbers" if phones else "needs_phone"
    _set(person, name=name, phone=phone, status=status, revision=str(uuid4()), hub_name=None,
         confirmation=None, confirmed_by=None, attempts=0, next_attempt=_now().isoformat())


async def capture(db, person_id, **evidence) -> None:
    if not enabled():
        return
    try:
        async with db.begin_nested():
            await observe(db, person_id, **evidence)
    except Exception as error:
        _log.warning("Contact capture deferred (%s)", type(error).__name__)


@asynccontextmanager
async def contact_context(channel: str, handle: str, user_text: str):
    if not enabled() or channel not in PRIVATE_CHANNELS:
        yield ""
        return
    async with AsyncSessionLocal() as db:
        await inbound_check(db, channel=channel, handle=handle)
        yield await clarification_note(db, channel=channel, handle=handle, user_text=user_text)


async def inbound_check(db, *, channel: str, handle: str) -> None:
    if not enabled() or channel != "whatsapp":
        return
    row = (await db.execute(select(Identity.person_id, Person.state[KEY]["status"].astext).join(
        Person, Person.id == Identity.person_id
    ).where(Identity.channel == channel, Identity.external_id == handle))).first()
    if row and row[1] == "needs_phone":
        await observe(db, row[0], channel=channel)
        await db.commit()


async def clarification_note(db, *, channel: str, handle: str, user_text: str) -> str:
    if not enabled() or channel not in PRIVATE_CHANNELS or not re.search(
        r"\b(?:name|contact|profile|phone|jina|nambari)\b", user_text or "", flags=re.IGNORECASE,
    ):
        return ""
    status = await db.scalar(select(Person.state[KEY]["status"].astext).join(
        Identity, Identity.person_id == Person.id
    ).where(Identity.channel == channel, Identity.external_id == handle))
    if status != "verify_name":
        return ""
    return ("A teammate is reviewing a mismatch in this contact's details. When relevant to "
            "their current request, ask them to state the full name to use. If they already "
            "answered in this chat, do not ask again. Never reveal any other name or account "
            "details. Record the name they actually give with capture_contact or capture_customer.")


async def _send(client, person_id, claim: dict) -> dict:
    response = await client.put(
        f"{settings.hub_api_url.rstrip('/')}/api/v1/neema/contacts/{person_id}",
        headers={"Authorization": f"Bearer {settings.hub_contact_sync_key}"},
        json={"name": claim["name"], "phone": claim["phone"], "confirmation": claim.get("confirmation")},
    )
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict) or result.get("status") not in (
        "linked", "shared_phone", "verify_name", "inactive_contact", "linked_phone_changed", "confirmation_expired",
    ):
        raise ValueError("Unexpected Hub contact status")
    if result["status"] == "linked" and not isinstance(result.get("customer_id"), int):
        raise ValueError("Hub response lacks a customer ID")
    if result["status"] == "verify_name" and not re.fullmatch(
        r"[a-f0-9]{64}", str(result.get("confirmation", ""))
    ):
        raise ValueError("Hub response lacks confirmation evidence")
    return result


async def drain_one(client) -> bool:
    """Lease one durable claim, then finish only the revision that was leased."""
    queue = Person.state[KEY]
    now = _now()
    async with AsyncSessionLocal() as db:
        person = await db.scalar(select(Person).where(
            Person.merged_into_id.is_(None),
            queue["status"].astext == "pending",
            queue["next_attempt"].astext <= now.isoformat(),
        ).order_by(queue["next_attempt"].astext).limit(1).with_for_update(key_share=True, skip_locked=True))
        if person is None:
            return False
        claim = person.state[KEY]
        person_id = person.id
        # Never use evidence that changed after this revision was queued.
        current_name = (names.decide(person.state) or {}).get("value", "")
        if current_name != claim["name"]:
            await observe(db, person_id, channel="whatsapp", retry=True)
            if person.state[KEY]["revision"] == claim["revision"]:
                _set(person, status="name_changed", confirmation=None, confirmed_by=None)
            await db.commit()
            return True
        if await _verified_numbers(db, person_id) != [claim["phone"]]:
            _set(person, status="needs_phone", confirmation=None, confirmed_by=None)
            await db.commit()
            return True
        _set(person, next_attempt=(now + timedelta(minutes=1)).isoformat())
        await db.commit()

    try:
        result = await _send(client, person_id, claim)
    except (httpx.HTTPError, ValueError) as error:
        _log.warning("Hub contact sync retry (%s)", type(error).__name__)
        result = {"status": "unavailable"}

    async with AsyncSessionLocal() as db:
        person = await lock_for_write(db, await db.get(Person, person_id))
        if person is None or person.merged_into_id or person.state.get(KEY, {}).get("revision") != claim["revision"]:
            return True
        attempts = claim["attempts"] + 1
        status = result["status"]
        if status == "unavailable" and attempts < 5:
            _set(person, attempts=attempts, next_attempt=(_now() + timedelta(seconds=15 * 2 ** attempts)).isoformat())
        else:
            _set(person, status=status, attempts=attempts, hub_name=result.get("hub_name"),
                 hub_customer_id=result.get("customer_id") or claim.get("hub_customer_id"),
                 confirmation=result.get("confirmation"), resolved_at=_now().isoformat())
        if (status == "linked" and claim.get("confirmed_by") and result.get("hub_name") != claim["name"]
                and names.is_personal(result.get("hub_name"))
                and (names.decide(person.state) or {}).get("value") == claim["name"]):
            await names.record(db, person, result["hub_name"], by="operator")
        await db.commit()
    return True


async def loop():
    if not enabled():
        return
    async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=3)) as client:
        while True:
            try:
                for _ in range(8):
                    if not await drain_one(client):
                        break
            except Exception as error:
                # Do not log request URLs, identifiers, or validation payloads.
                _log.error("Contact sync worker will retry (%s)", type(error).__name__)
            await asyncio.sleep(5)
