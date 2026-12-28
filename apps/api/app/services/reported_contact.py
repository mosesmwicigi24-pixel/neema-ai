"""Contact details explicitly shared in private inbound text.

These are staff-visible observations. They never become identity keys, Hub
lookup inputs or addresses for outbound messages.
"""

import logging
import re
from datetime import datetime, timedelta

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
_NATIONAL_PHONE = re.compile(r"(?<![\w+])(?:[0-9][ .()\-]*){7,14}[0-9](?![\w+]|[ .()\-]*[0-9])")
_PHONE_REQUEST = re.compile(r"\b(?:whats\s*app|phone|mobile|contact)\s+number\b", re.I)
_PHONE_REQUEST_OWNER = re.compile(r"\b(?:your|reach you|contact you|call you|you use)\b", re.I)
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


def country_evidence(state: dict | None, *, at: datetime | None = None) -> str | None:
    """Only a stated or staff-confirmed country can resolve local chat digits."""
    geo = (state or {}).get("geo") or {}
    for field in ("confirmed_residence", "probable_country"):
        item = geo.get(field) or {}
        if item.get("by") not in ("stated", "operator") or item.get("confidence") not in ("confirmed", "high"):
            continue
        if at is not None:
            try:
                if datetime.fromisoformat(item["at"]) > at:
                    continue
            except (KeyError, TypeError, ValueError):
                continue
        iso = item.get("value")
        if isinstance(iso, str) and iso in phonenumbers.SUPPORTED_REGIONS:
            return iso
    return None


def national_phone(text: str, region: str) -> str | None:
    """Parse against a specific country, without the default Kenya fallback."""
    try:
        parsed = phonenumbers.parse(text, region)
    except phonenumbers.NumberParseException:
        return None
    if phonenumbers.is_valid_number_for_region(parsed, region):
        return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    return None


def extract(text: str | None, *, channel: str, meta: dict | None = None,
            region: str | None = None, phone_requested: bool = False) -> dict[str, str]:
    """Accept explicit contact evidence, with local digits only in a known country."""
    if channel not in PRIVATE_CHANNELS or not text or len(text) > 1000:
        return {}
    if (meta or {}).get("forwarded") or (meta or {}).get("kind") or _NONCONTACT.search(text):
        return {}
    if any(line.lstrip().startswith((">", "“", '"')) for line in text.splitlines()):
        return {}
    out = {}
    international = list(_PHONE.finditer(text))
    # A second local number must not be hidden by the international pattern.
    rest = _PHONE.sub(" ", text)
    ambiguous_phone = bool(international and _NATIONAL_PHONE.search(rest))
    phone_pattern = _PHONE if not region or international else _NATIONAL_PHONE
    for field, pattern, cue in (("phone", phone_pattern, _PHONE_CUE), ("email", _EMAIL, _EMAIL_CUE)):
        if field == "phone" and ambiguous_phone:
            continue
        matches = list(pattern.finditer(text))
        if len(matches) != 1:
            continue
        match = matches[0]
        preceding = _CUE_ENDING.sub("", text[:match.start()].rstrip(" \t:,-"))
        following = text[match.end():].lstrip(" \t,:-")
        # An explicit ownership cue must touch the value; another number or an
        # unrelated mention elsewhere in the text cannot supply context.
        bare = text.strip().rstrip(".") == match[0]
        local = field == "phone" and pattern is _NATIONAL_PHONE
        if local and bare and not phone_requested:
            continue
        if not (bare or any(c.end() == len(preceding) for c in cue.finditer(preceding))
                or cue.match(following)):
            continue
        if field == "phone":
            value = national_phone(match[0], region) if local else _international_phone(match[0])
        else:
            value = match[0]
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


async def _phone_requested(db, conversation_id, at: datetime) -> bool:
    if not conversation_id:
        return False
    question = (await db.execute(select(Message.text).where(
        Message.conversation_id == conversation_id,
        Message.direction == MsgDirection.outbound,
        Message.created_at < at, Message.created_at >= at - timedelta(hours=24),
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))).scalar_one_or_none()
    return any("?" in line and _PHONE_REQUEST.search(line) and _PHONE_REQUEST_OWNER.search(line)
               and not _NONCONTACT.search(line)
               for line in (question or "").splitlines())


async def recent_observations(db, person_id, conversations, fields: set[str], state=None,
                              *, limit: int = 30) -> dict[str, dict]:
    """Recover evidence with its original message identity and timestamp."""
    ids = [c.id for c in conversations if c.person_id == person_id and c.channel in PRIVATE_CHANNELS]
    if not person_id or not ids or not fields:
        return {}
    messages = await db.execute(select(Message.text, Message.channel, Message.raw_meta, Message.conversation_id, Message.created_at, Message.id).where(
        Message.conversation_id.in_(ids), Message.person_id == person_id,
        Message.channel.in_(PRIVATE_CHANNELS), Message.direction == MsgDirection.inbound,
        Message.sender == MsgSender.user, Message.media_type.is_(None), Message.comment_context.is_(None),
        Message.text.is_not(None),
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(limit))
    found = {}
    for text, channel, meta, conversation_id, at, message_id in messages:
        region = country_evidence(state, at=at)
        requested = bool(region and _NATIONAL_PHONE.fullmatch(text.strip().rstrip("."))
                         and await _phone_requested(db, conversation_id, at))
        for field, value in extract(text, channel=channel, meta=meta, region=region,
                                    phone_requested=requested).items():
            if field in fields:
                found.setdefault(field, {"value": value, "channel": channel, "at": at.isoformat(),
                                         "conversation_id": str(conversation_id), "message_id": str(message_id)})
        if fields <= found.keys():
            break
    return found


async def recent_values(db, person_id, conversations, fields: set[str], state=None, *, limit: int = 30) -> dict[str, str]:
    observations = await recent_observations(db, person_id, conversations, fields, state, limit=limit)
    return {field: observation["value"] for field, observation in observations.items()}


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
    reported.update(await recent_values(db, person_id, conversations, missing, state))
    return {field: value for field, value in reported.items()
            if (to_e164(profile[field]) if field == "phone" else profile[field]) != value}


def merge_observations(state: dict, incoming: dict[str, dict]) -> dict:
    """Keep the newest evidence and a bounded history of changed values."""
    observations = dict(state.get(KEY) or {})
    for field, observation in incoming.items():
        previous = observations.get(field, {})
        if previous.get("at", "") >= observation["at"]:
            continue
        history = list(previous.get("history") or [])
        if previous.get("value") and previous["value"] != observation["value"]:
            history.append({key: value for key, value in previous.items() if key != "history"})
        observations[field] = {**observation, **({"history": history[-5:]} if history else {})}
    return {**state, KEY: observations} if observations != state.get(KEY) else state


async def record(db, person_id, *, text, channel, at, meta=None, conversation_id=None) -> bool:
    if not person_id or not text or len(text) > 1000 or channel not in PRIVATE_CHANNELS:
        return False
    details = extract(text, channel=channel, meta=meta)
    possible_local = bool(_NATIONAL_PHONE.search(text) and not _PHONE.search(text)
                          and not _NONCONTACT.search(text) and not (meta or {}).get("kind")
                          and not (meta or {}).get("forwarded"))
    if not details and not possible_local:
        return False
    reconsidered = False
    try:
        async with db.begin_nested():
            person = await db.get(Person, person_id)
            if person is None or person.merged_into_id:
                return False
            region = country_evidence(person.state) if possible_local else None
            if region:
                requested = bool(_NATIONAL_PHONE.fullmatch(text.strip().rstrip("."))
                                 and await _phone_requested(db, conversation_id, at))
                details.update(extract(text, channel=channel, meta=meta, region=region,
                                       phone_requested=requested))
            if not details:
                return False
            reconsidered = "phone" in details and channel in ("messenger", "instagram")
            if reconsidered:
                from app.services import purchase_link
                await purchase_link.lock_phone(db, details["phone"])
            person = await lock_for_write(db, person)
            if person is None or person.merged_into_id:
                return reconsidered
            state = person.state or {}
            if region and country_evidence(state) != region:
                # Never link digits using a country changed during the capture.
                details.pop("phone", None)
            if not details:
                return reconsidered
            observations = {field: {"value": value, "channel": channel, "at": at.isoformat(),
                                     **({"conversation_id": str(conversation_id)} if conversation_id else {})}
                            for field, value in details.items()}
            person.state = merge_observations(state, observations)
    except Exception as exc:
        _log.warning("Could not record a contact detail from %s text (%s)", channel, type(exc).__name__)
        return reconsidered

    if reconsidered and "phone" in details:
        try:
            from app.services import purchase_link
            async with db.begin_nested():
                await purchase_link.on_contact(db, person_id)
        except Exception:
            _log.exception("Could not reconsider purchase-linked contact")
    return reconsidered
