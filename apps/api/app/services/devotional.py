"""SCRIPTURE AND BLESSINGS WITH NO ENQUIRY — thanked once, then quiet.

Owner, 2026-12-07: "check intent more closely and if it is not explicit, stop
chat wisely and accurately. Someone sending scriptures or messages, appreciate
and then go quiet, until a direct enquiry."

What was happening: pacing (agent/cooling) never counted these messages. Its
buying signal reads any digit and words like "bread", "wine", "cross",
"pastor" as a buyer talking, so "John 3:16 — I am the bread of life" was
answered in full, every time, for as long as the verses kept coming.

The rule reads WHAT the message is, never who sent it or from where (the
10 Nov directive stands: nationality, religion and ministry are never read):

  a message that is scripture, a prayer, a blessing or a sermon, with no
  question, no price, no order and no item asked for —
      the first one  → one short line of thanks: no question, no offer;
      the next ones  → no automatic reply;
  a question, a price, an order or an item from the same person is a direct
  enquiry: answered in full, and the count starts again.

Left alone: a message with a photo or a voice note (the writer sees it), a
thread with an order, a cart or a complaint in play, a complaint, a payment
claim, a request for a person. Best-effort: no redis or any error → no
verdict, and the turn runs as it always did.
"""
from __future__ import annotations

import logging
import re

_log = logging.getLogger("neema.intent")

QUIET_DAYS = 7          # a week without one, and the next is thanked afresh

_BOOKS = (
    r"genesis|exodus|leviticus|numbers|deuteronomy|joshua|judges|ruth|samuel|kings|chronicles|ezra|"
    r"nehemiah|esther|job|psalms?|proverbs|ecclesiastes|song of (?:songs|solomon)|isaiah|jeremiah|"
    r"lamentations|ezekiel|daniel|hosea|joel|amos|obadiah|jonah|micah|nahum|habakkuk|zephaniah|haggai|"
    r"zechariah|malachi|matthew|mark|luke|john|acts|romans|corinthians|galatians|ephesians|philippians|"
    r"colossians|thessalonians|timothy|titus|philemon|hebrews|james|peter|jude|revelations?|"
    # the short forms people type
    r"gen|exod?|deut|ps|prov|isa|jer|matt?|mk|lk|jn|rom|cor|gal|eph|phil|col|thess|tim|heb|rev|"
    # Swahili
    r"mwanzo|kutoka|zaburi|mithali|isaya|yeremia|mathayo|marko|luka|yohana|matendo|warumi|wakorintho|"
    r"waefeso|wafilipi|waebrania|yakobo|petro|ufunuo")
# "John 3:16", "1 Cor. 13:4-7", "Psalm 23", "Zaburi 23:1"
_REF_RE = re.compile(
    r"(?<![a-z])(?:[1-3]\s?)?(?:" + _BOOKS + r")\.?\s+\d{1,3}(?:\s?[:.]\s?\d{1,3}(?:\s?[-–]\s?\d{1,3})?)?(?![a-z\d])",
    re.IGNORECASE)
# Words of worship. Two different ones make a message a blessing or a prayer.
_WORSHIP_RE = re.compile(
    r"(?<![a-z])(?:amen|amina|hallelujah|halleluyah|alleluia|haleluya|god|lord|jesus|christ|holy spirit|"
    r"almighty|saviou?r|bless(?:ed|ings?|es)?|pray(?:er|ers|ing|ed)?|praise(?:d|s)?|glory|grace|mercy|"
    r"faith|gospel|scriptures?|verse|sermon|devotion(?:al)?|word of god|in jesus'? name|shalom|"
    r"mungu|bwana|yesu|kristo|roho mtakatifu|baraka|barikiwa|ubarikiwe|mbarikiwe|maombi|sala|sifa|"
    r"utukufu|neema ya|injili|neno la mungu)(?![a-z])", re.IGNORECASE)
# What we sell and how people ask for it: any of these and the message is an
# enquiry, not a devotion. (Bread, wine, cross and oil are left out on
# purpose — they are in every second verse; a price or an order beside them
# is caught by the purchase step.)
_GOODS_RE = re.compile(
    r"(?<![a-z])(?:cassocks?|kasoki|surplices?|albs?|stoles?|stola|chasubles?|copes?|gowns?|robes?|joho|"
    r"collars?|kola|shirts?|shati|cinctures?|vestments?|mavazi|chalices?|patens?|trays?|sinia|cups?|"
    r"vikombe|wafers?|hosts?|thuribles?|incense|candles?|mishumaa|mitres?|croziers?|"
    r"catalog(?:ue)?|products?|bidhaa|items?|shop|duka|deliver\w*|shipping|sizes?|measurements?|"
    r"do you (?:have|sell|make)|i (?:need|want)|looking for|nataka|natafuta|mnauza|mnayo)(?![a-z])",
    re.IGNORECASE)


def _asks(t: str) -> bool:
    """A question — but "May the Lord bless you" is a blessing, not one."""
    from app.agent.cooling import is_question
    if "?" in t:
        return True
    return is_question(t) and not re.match(r"may\b", t, re.IGNORECASE)


def is_devotional(text: str | None) -> bool:
    """Scripture, a prayer, a blessing or a sermon — and nothing that asks us
    anything. A question, a price, an order or an item named makes it an
    enquiry, whatever verse sits beside it."""
    t = " ".join((text or "").split())
    if len(t) < 12:
        return False                       # "Amen", "God bless" — the closer gate's business
    from app.services.buyer_intent import has_purchase_step
    if _asks(t) or has_purchase_step(t) or _GOODS_RE.search(t):
        return False
    if _REF_RE.search(t):
        return True
    return len({m.group(0).lower() for m in _WORSHIP_RE.finditer(t)}) >= 2


def is_enquiry(text: str | None) -> bool:
    """A direct enquiry: the thing that ends the quiet."""
    t = " ".join((text or "").split())
    if not t:
        return False
    from app.services.buyer_intent import has_purchase_step
    return bool(_asks(t) or has_purchase_step(t) or _GOODS_RE.search(t))


THANKS_NOTE = (
    "\n\n(INTENT: this message is scripture, a prayer or a blessing, and asks us nothing. Read it in the "
    "WHOLE conversation first: if it is in fact their answer to something you asked, or part of an order "
    "in progress, answer that normally and ignore this note. Otherwise reply with ONE short, warm line "
    "that thanks them for it, in their language. Stop there: no question, no product, no price, no offer, "
    "no scripture of your own, no invitation to chat. Do not call pause_conversation.)")


def _key(channel: str, key: str) -> str:
    return f"intent:devotional:{channel}:{key}"


async def decide(db, redis, *, channel: str, key: str, text: str,
                 has_media: bool = False) -> dict | None:
    """What the live turn does with a devotional message, before any token is
    bought:

    None — not one (or nothing can be counted): answer as always.
    {"action": "note", "note"} — the first: one line of thanks.
    {"action": "silence", "why": "devotional"} — thanked already: no reply.

    A direct enquiry clears the count. Fails open."""
    t = " ".join((text or "").split())
    if not t or has_media or redis is None:
        return None
    try:
        if not is_devotional(t):
            if is_enquiry(t):
                await redis.delete(_key(channel, key))
            return None
        from app.services.buyer_intent import protected
        if protected(t):
            return None
        from app.agent.cooling import business_in_play
        if await business_in_play(db, channel, key):
            return None
        n = int(await redis.incr(_key(channel, key)))
        await redis.expire(_key(channel, key), QUIET_DAYS * 86400)
        if n <= 1:
            return {"action": "note", "note": THANKS_NOTE}
        return {"action": "silence", "why": "devotional", "count": n}
    except Exception as exc:
        _log.warning("devotional reading failed open for %s/%s: %s", channel, key, exc)
        return None
