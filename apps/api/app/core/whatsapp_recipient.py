"""WhatsApp recipient identity without changing case or dropping the country prefix."""
import re

ACCOUNT_ID_PATTERN = r"[A-Z]{2}[.][A-Za-z0-9]{1,128}"
_ACCOUNT_ID = re.compile(ACCOUNT_ID_PATTERN)


def account_id(value) -> str | None:
    return value if isinstance(value, str) and _ACCOUNT_ID.fullmatch(value) else None


def recipient_field(value: str, *, phone_field: str = "to") -> dict[str, str]:
    if account_id(value):
        return {"recipient": value}
    return {phone_field: value.lstrip("+")}


def recipient_phone(value: str | None) -> str | None:
    """A phone-shaped WhatsApp recipient always includes the calling code."""
    from app.core.phone import to_e164

    if isinstance(value, str) and re.fullmatch(r"\+?[1-9][0-9]{6,14}", value):
        return to_e164("+" + value.lstrip("+"), proven=True)
    return None


def contact_profiles(contacts: list) -> dict[str, dict[str, str]]:
    """Index the profile fields Meta attests together on a single contact."""
    profiles = {}
    for contact in contacts:
        if not isinstance(contact, dict):
            continue
        profile = contact.get("profile") or {}
        if not isinstance(profile, dict):
            profile = {}
        fields = {}
        for key in ("name", "username"):
            value = profile.get(key)
            if isinstance(value, str) and value.strip():
                fields[key] = value.strip()[:200]
        recipient = account_id(contact.get("user_id"))
        if recipient:
            fields["account_id"] = recipient
        wa_id = contact.get("wa_id")
        if phone := recipient_phone(wa_id):
            fields["phone"] = phone
            profiles[wa_id] = fields
            profiles[wa_id.lstrip("+")] = fields
        if recipient:
            profiles[recipient] = fields
    return profiles


def contact_names(contacts: list) -> dict[str, str | None]:
    return {key: profile.get("name") for key, profile in contact_profiles(contacts).items()}
