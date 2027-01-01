"""One seasonal salutation per customer, only on a normal private inbound reply."""

import logging
import re
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.models.app_setting import AppSetting
from app.models.person import Identity, Person
from app.services import customer_state, names

_log = logging.getLogger(__name__)
_NAIROBI = timezone(timedelta(hours=3))
_START, _END = date(2027, 1, 1), date(2027, 1, 16)
_PREFIX = "new_year_2027:"
_WORDING = {
    "en": ("Happy and blessed New Year 2027", "May this year be filled with God’s grace, favour and abundant blessings."),
    "sw": ("Heri ya mwaka mpya wa 2027 wenye baraka", "Mwaka huu ujazwe neema, fadhili na baraka tele za Mungu."),
    "fr": ("Bonne et heureuse année 2027, pleine de bénédictions", "Que cette année soit remplie de la grâce, de la faveur et des abondantes bénédictions de Dieu."),
    "pt": ("Feliz e abençoado Ano Novo de 2027", "Que este ano seja repleto da graça, do favor e das abundantes bênçãos de Deus."),
    "hi": ("2027 का नव वर्ष मंगलमय और आशीषों से भरा हो", "ईश्वर की कृपा और भरपूर आशीषें इस वर्ष आप पर बनी रहें।"),
    "ar": ("عام 2027 سعيد ومبارك", "ليكن هذا العام مليئًا بنعمة الله وفضله وبركاته الوفيرة."),
    "am": ("መልካምና የተባረከ አዲስ ዓመት 2027", "ይህ ዓመት በእግዚአብሔር ጸጋና በብዙ በረከት የተሞላ ይሁን።"),
}
_OPENING = re.compile(
    r"^(?:good (?:morning|afternoon|evening|day)|hello|hi|habari(?: za (?:asubuhi|mchana|jioni))?"
    r"|bonjour|bonsoir|olá|praise God|praise the Lord|shalom"
    r"|happy (?:and blessed )?new year(?: 2027)?(?: to you too)?"
    r"|heri ya mwaka mpya(?: wa 2027)?|bonne année(?: 2027)?|feliz ano novo(?: de 2027)?"
    r"|नमस्ते|सुप्रभात|शुभ संध्या|जय मसीह की|صباح الخير|مساء الخير|مرحبًا|مرحبا|السلام عليكم"
    r"|ሰላም|እንደምን አደሩ)(?=[\s,.!،।።؟؟]|$)",
    re.IGNORECASE,
)


def active(now: datetime | None = None) -> bool:
    today = (now or datetime.now(timezone.utc)).astimezone(_NAIROBI).date()
    return _START <= today < _END


def salutation(name: str | None) -> str:
    personal, _ = names.for_agent(name)
    words = personal.split()
    if not words:
        return ""
    if len(words) > 1 and words[0].lower().rstrip(".") in {title.lower().rstrip(".") for title in names.TITLES}:
        return " ".join(words[:2])
    return words[0]


def greeting(language: str, name: str) -> str:
    title, wish = _WORDING[language]
    return f"{title}{', ' + name if name else ''}! {wish}"


def without_opening(reply: str, name: str) -> str:
    """Remove an ordinary salutation only when its boundary is explicit."""
    text = reply.strip()
    match = _OPENING.match(text)
    if not match:
        return text
    rest = text[match.end():].lstrip()
    if name:
        # Preserve the reply's substance, including names mentioned in it.
        for address in (name, name.split()[-1]):
            named = re.match(r"^[,،]?\s*" + re.escape(address) + r"(?=[,.!،।።\s]|$)", rest, re.I)
            if named:
                rest = rest[named.end():].lstrip()
                break
    if rest and rest[0] not in ",.!،।።":
        return text
    rest = rest.lstrip(" ,.!،।።\n")
    if rest:
        return rest[0].upper() + rest[1:]
    return ""


async def _reserve(db, person_id) -> bool:
    # The existing settings table gives a durable unique key. The atomic insert
    # also prevents two linked channels from reserving the greeting concurrently.
    claim = insert(AppSetting).values(id=f"{_PREFIX}{person_id}", value="reserved").on_conflict_do_nothing()
    return await db.scalar(claim.returning(AppSetting.id)) is not None


async def decorate(channel: str, key: str, inbound: str, reply: str, facts: dict) -> str:
    """Reserve one attempt before delivery; a failure here leaves the reply intact.

    A send with an uncertain provider outcome must not reissue the blessing.
    Identity and language are already established by the normal inbound path.
    """
    if not facts.get("seasonal_greeting") or not active() or not reply.strip():
        return reply
    try:
        from app.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            person = await db.scalar(
                select(Person).join(Identity, Identity.person_id == Person.id).where(
                    Identity.channel == channel, Identity.external_id == key,
                    Person.merged_into_id.is_(None),
                ))
            if person is None:
                return reply
            language = customer_state.guess_language(inbound) or customer_state.language_of(person) or customer_state.guess_language(reply)
            if language not in _WORDING:
                return reply
            name = salutation(person.display_name)
            if not active() or not await _reserve(db, person.id):
                return reply
            await db.commit()
        # Never add another full blessing if the customer initiated a New Year
        # greeting and the writer has already used the approved salutation.
        seasonal = greeting(language, name)
        if reply.startswith(seasonal):
            return reply
        body = without_opening(reply, name)
        return seasonal + ("\n\n" + body if body else "")
    except Exception as exc:
        _log.warning("Seasonal greeting unavailable (%s)", type(exc).__name__)
        return reply
