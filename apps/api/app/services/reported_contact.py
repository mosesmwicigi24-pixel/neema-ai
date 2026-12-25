"""Contact details explicitly shared in private inbound text.

These are staff-visible observations. They never become identity keys, Hub
lookup inputs or addresses for outbound messages.
"""

import logging
import re

import phonenumbers
from sqlalchemy import select

from app.core.phone import to_e164
from app.models.message import Message, MsgDirection, MsgSender
from app.models.person import Person
from app.services.state_lock import lock_for_write

PRIVATE_CHANNELS = ("messenger", "instagram", "whatsapp")
_PRIVATE_SOURCES = {f"{channel}_capture" for channel in PRIVATE_CHANNELS}
KEY = "reported_contact"
_log = logging.getLogger(__name__)

_PHONE = re.compile(r"(?<![\w+])(?:\+|00)[1-9](?:[ .()\-]*[0-9]){6,14}(?![\w+]|[ .()\-]*[0-9])")
_EMAIL = re.compile(r"(?<![\w@])([a-z0-9][a-z0-9.!#$%&'*+/=?^_`{|}~-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)+)(?![\w@])", re.I)
_PHONE_CUE = re.compile(
    r"\b(?:my (?:phone|whats\s*app|mobile|contact)(?: number)?|my number|call me|reach me|"
    r"(?:nambari|namba|number)(?:\s+ya\s+simu)?\s+yangu|(?:mon|meu) (?:numéro|numero|número|whatsapp)|"
    r"mi (?:teléfono|número|whatsapp))\b", re.I,
)
_EMAIL_CUE = re.compile(r"\b(?:my (?:e-?mail|email address)|e-?mail me|mon (?:e-?mail|courriel)|"
                        r"barua pepe yangu|(?:meu|mi) e-?mail|mi correo)\b", re.I)
_NONCONTACT = re.compile(r"https?://|\b(?:forwarded|fwd|invoice|receipt|mpesa|m-pesa|payment code|"
                         r"tracking number|otp|verification code)\b", re.I)
_CUE_ENDING = re.compile(r"\s+(?:is|est|ni|es|é)\Z", re.I)


def extract(text: str | None, *, channel: str, meta: dict | None = None) -> dict[str, str]:
    """Accept one explicit international phone or email per field from typed text."""
    if channel not in PRIVATE_CHANNELS or not text or len(text) > 1000:
        return {}
    if (meta or {}).get("forwarded") or (meta or {}).get("kind") or _NONCONTACT.search(text):
        return {}
    if any(line.lstrip().startswith((">", "“", '"')) for line in text.splitlines()):
        return {}
    out = {}
    for field, pattern, cue in (("phone", _PHONE, _PHONE_CUE), ("email", _EMAIL, _EMAIL_CUE)):
        matches = list(pattern.finditer(text))
        if len(matches) != 1:
            continue
        match = matches[0]
        preceding = _CUE_ENDING.sub("", text[:match.start()].rstrip(" \t:,-"))
        following = text[match.end():].lstrip(" \t,:-")
        # An explicit ownership cue must touch the value; another number or an
        # unrelated mention elsewhere in the text cannot supply context.
        if not (text.strip().rstrip(".") == match[0]
                or any(c.end() == len(preceding) for c in cue.finditer(preceding))
                or cue.match(following)):
            continue
        value = _international_phone(match[0]) if field == "phone" else match[0]
        if value and len(value) <= 200:
            out[field] = value
    return out


def _international_phone(text: str) -> str | None:
    candidate = "+" + (text[2:] if text.startswith("00") else text[1:])
    try:
        parsed = phonenumbers.parse(candidate)
    except phonenumbers.NumberParseException:
        return None
    # Display a possible number as evidence even if provider allocations have
    # moved ahead of the library. This value is not an address for sending.
    if phonenumbers.is_possible_number(parsed):
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    return None


def values(state: dict | None) -> dict[str, str]:
    return {field: observation["value"] for field, observation in ((state or {}).get(KEY) or {}).items()
            if field in ("phone", "email") and observation.get("value")}


async def recent_values(db, person_id, conversations, fields: set[str]) -> dict[str, str]:
    """Recover evidence from older threads on read without changing those records."""
    ids = [c.id for c in conversations if c.person_id == person_id and c.channel in PRIVATE_CHANNELS]
    if not person_id or not ids or not fields:
        return {}
    messages = await db.execute(select(Message.text, Message.channel, Message.raw_meta).where(
        Message.conversation_id.in_(ids), Message.person_id == person_id,
        Message.channel.in_(PRIVATE_CHANNELS), Message.direction == MsgDirection.inbound,
        Message.sender == MsgSender.user, Message.media_type.is_(None), Message.comment_context.is_(None),
        Message.text.is_not(None),
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(30))
    found = {}
    for text, channel, meta in messages:
        for field, value in extract(text, channel=channel, meta=meta).items():
            if field in fields:
                found.setdefault(field, value)
        if fields <= found.keys():
            break
    return found


async def profile_values(db, person_id, state, conversations, captured_phones, profile) -> dict[str, str]:
    """Project saved claims alongside the regular fields, including older capture formats."""
    reported = values(state)
    if "phone" not in reported and (conflict := to_e164((state or {}).get("unverified_whatsapp"))):
        reported["phone"] = conflict
    if "phone" not in reported and not profile["phone"]:
        candidates = {p.value for p in captured_phones
                      if p.confidence == "self_reported" and p.source in _PRIVATE_SOURCES
                      and not (p.raw or {}).get("region_assumed")}
        if len(candidates) == 1:
            reported["phone"] = candidates.pop()
    missing = {field for field in ("phone", "email") if not profile[field] and field not in reported}
    reported.update(await recent_values(db, person_id, conversations, missing))
    return {field: value for field, value in reported.items()
            if (to_e164(profile[field]) if field == "phone" else profile[field]) != value}


async def record(db, person_id, *, text, channel, at, meta=None) -> bool:
    details = extract(text, channel=channel, meta=meta)
    if not person_id or not details:
        return False
    try:
        async with db.begin_nested():
            if "phone" in details and channel in ("messenger", "instagram"):
                from app.services import purchase_link
                await purchase_link.lock_phone(db, details["phone"])
            person = await lock_for_write(db, await db.get(Person, person_id))
            if person is None or person.merged_into_id:
                return False
            state = person.state or {}
            observations = dict(state.get(KEY) or {})
            recorded_at = at.isoformat()
            for field, value in details.items():
                previous = observations.get(field, {})
                if previous.get("at", "") < recorded_at:
                    observations[field] = {"value": value, "channel": channel, "at": recorded_at}
            if observations != state.get(KEY):
                person.state = {**state, KEY: observations}
    except Exception as exc:
        _log.warning("Could not record a contact detail from %s text (%s)", channel, type(exc).__name__)

    if "phone" in details and channel in ("messenger", "instagram"):
        try:
            from app.services import purchase_link
            async with db.begin_nested():
                await purchase_link.on_contact(db, person_id)
        except Exception:
            _log.exception("Could not reconsider purchase-linked contact")
        return True  # The caller may need to refresh its identity/thread after the merge attempt.
    return False
