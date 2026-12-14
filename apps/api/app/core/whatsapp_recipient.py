"""WhatsApp recipient identity without changing case or dropping the country prefix."""
import re

_ACCOUNT_ID = re.compile(r"[A-Z]{2}\.[A-Za-z0-9]{1,128}")


def account_id(value) -> str | None:
    return value if isinstance(value, str) and _ACCOUNT_ID.fullmatch(value) else None


def recipient_field(value: str, *, phone_field: str = "to") -> dict[str, str]:
    if account_id(value):
        return {"recipient": value}
    return {phone_field: value.lstrip("+")}


def contact_names(contacts: list) -> dict[str, str | None]:
    names = {}
    for contact in contacts:
        name = (contact.get("profile") or {}).get("name")
        for value in (contact.get("wa_id"), account_id(contact.get("user_id"))):
            if value:
                names[str(value)] = name
    return names
