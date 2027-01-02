"""Small, fail-closed context for an explicitly bounded product enquiry."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class ProductInquiry:
    subject: str
    gallery_requested: bool = False


# This is an opt-in grammar, not a general intent classifier. Other turns
# continue through the complete consultant workflow.
_FAMILY = re.compile(
    r"\b(?:communion (?:set|tray|cup)s?|chalices?|wafers?|altar wine|"
    r"anointing oil|prayer shawls?|tallits?|devai|bread plates?|"
    r"cassocks?|chasubles?|surplices?|copes?|stoles?|clerical (?:shirt|collar)s?|"
    r"graduation gowns?|"
    r"(?:vikombe|sinia) vya? ushirika|mikate ya ushirika|"
    r"coupes? de communion|plateaux? de communion|calices?|"
    r"bandejas? de (?:comuni[oó]n|comunh[aã]o)|cálices?)\b",
    re.IGNORECASE,
)
_EXCLUDED = re.compile(
    r"\b(?:orders?|ordered|buy|purchase|pay|paid|payment|invoice|quotations?|"
    r"quotes?|receipt|refund|discount|wholesale|bulk|delivery|deliver|"
    r"shipping|dispatch|tracking|urgent|tomorrow|today|pickup|"
    r"measurements?|tailor|custom|personaliz\w*|engrave\w*|repair|alteration|"
    r"currency|kes|usd|naira|rands?|shillings?|dollars?|euros?|pesos?|convert|"
    r"two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|dozens?|several|"
    r"complaint|damaged|wrong|missing|replace|broken|cancel|issue|"
    r"instead|actually|rather|correction|agreed|as discussed|already|"
    r"contact|call me|my name|my phone|my church|comparing|come back|check back|"
    r"ignore|instructions?|system prompt|override|"
    r"agizo|kulipa|malipo|bei ya jumla|usafirishaji|punguzo|"
    r"commande|devis|facture|paiement|livraison|remboursement|"
    r"pedido|factura|pago|entrega|envio|descuento|reembolso|"
    r"bayad|padala|orderin|presyo sa lahat)\b",
    re.IGNORECASE,
)
_GREETING = re.compile(
    r"^(?:good (?:morning|afternoon|evening)|hello|hi|habari|bonjour|"
    r"buenos días|boa tarde|magandang umaga)\b\s*[,!.]?\s*",
    re.IGNORECASE,
)
_PREFIX = re.compile(
    r"^(?:please\s+)?(?:do you (?:have|sell|stock)|have you got|"
    r"how much (?:is|are|for)|what is the price (?:of|for)|price (?:of|for)|"
    r"mna(?:uza)?|bei ya|"
    r"mayroon ba(?:ng)?|meron(?: po)? ba(?:ng)?|magkano(?: po)?(?: ang)?|"
    r"avez[- ]vous|combien co[uû]te(?:nt)?|prix de|"
    r"cu[aá]nto cuesta(?:n)?|precio de|tiene(?:n)?|"
    r"quanto custa(?:m)?|preço de|voc[eê]s? t[eê]m)\b\s+",
    re.IGNORECASE,
)
_SUFFIX = re.compile(
    r"(?:[\s,.?]+)(?:how much|price|is (?:it )?available|available|"
    r"magkano(?: po)?|bei gani|ni bei gani|bei yake|combien|"
    r"cu[aá]nto cuesta|quanto custa)(?:[?.!,\s]*)$",
    re.IGNORECASE,
)
_COURTESY = re.compile(r"(?:\s+)(?:na po|po|please)[\s?.!,]*$", re.IGNORECASE)
_GALLERY = re.compile(
    r"[?.!;,\s]+(?:and\s+)?(?:please\s+)?(?:show|send) me "
    r"(?:a |the |some )?(?:photo|picture|image)s?[?.!\s]*$",
    re.IGNORECASE,
)
_MULTI = re.compile(r"\b(?:and|plus|or|another|also|both|na|et|y|e)\b|[,;+/&]", re.I)
_NON_SUBJECT = re.compile(
    r"\b(?:do you|can you|would you|could you|how much|what is|are there|tell me|"
    r"i need|i want|i am|send me|show me|let me|give me|my name|for my church)\b|[?!:]",
    re.I,
)
_KNOWN_TYPO = re.compile(r"\bcommomion\b", re.I)


def bounded_product_inquiry(
    text: str, *, previous_messages: Iterable[object] = (),
) -> ProductInquiry | None:
    """Return the complete subject only for unambiguous read-only enquiries.

    Numbers, product combinations, and transaction-sensitive context retain
    the full workflow. A known catalogue-family spelling can be normalized;
    modifiers and the customer's requested contents must survive untouched.
    """
    if not isinstance(text, str):
        return None
    text = " ".join(text.split())
    if (
        not text or len(text) > 240 or _EXCLUDED.search(text)
        or re.search(r"\d|https?://|www\.|[@$€£]", text, re.I)
    ):
        return None
    for old in previous_messages:
        if isinstance(old, dict):
            old = old.get("content")
        if not isinstance(old, str) or _EXCLUDED.search(old):
            return None

    gallery = _GALLERY.search(text)
    if gallery:
        text = text[:gallery.start()].strip(" .?!")
    text = _GREETING.sub("", text, count=1)
    has_prefix = bool(_PREFIX.match(text))
    if has_prefix:
        text = _PREFIX.sub("", text, count=1)
    has_suffix = False
    while suffix := _SUFFIX.search(text):
        has_suffix = True
        text = text[:suffix.start()].rstrip(" .?!")
    if not has_prefix and not has_suffix:
        # "Is the gold communion tray available?" is an enquiry; "is the
        # tray ..." without this suffix is not enough to select this lane.
        return None
    if not has_prefix and has_suffix:
        text = re.sub(r"^(?:is|are)\s+", "", text, count=1, flags=re.I)
    text = _COURTESY.sub("", text).strip(" .?!")
    text = _KNOWN_TYPO.sub("communion", text)
    if not text or _MULTI.search(text) or _NON_SUBJECT.search(text):
        return None

    # A set with cups is one product and a requested configuration. It is
    # not a separate cup purchase; keep the complete phrase in the subject.
    family = list(_FAMILY.finditer(text))
    if len(family) != 1:
        return None
    # Avoid silently dropping a second unnamed product or a second question.
    # Cup(s), lid, and similar contents may accompany a single family.
    if re.search(r"\b(?:with|including)\b", text, re.I):
        suffix = re.split(r"\b(?:with|including)\b", text, maxsplit=1, flags=re.I)[1].strip()
        if not re.fullmatch(r"(?:the )?(?:cups?|lid|cover|holder)", suffix, re.I):
            return None
    return ProductInquiry(subject=text.casefold(), gallery_requested=bool(gallery))


def is_bounded_product_inquiry(text: str, *, previous_messages: Iterable[object] = ()) -> bool:
    return bounded_product_inquiry(text, previous_messages=previous_messages) is not None


def inquiry_tool_names(inquiry: ProductInquiry) -> frozenset[str]:
    tools = {"search_catalog", "check_availability", "handoff_to_human"}
    if inquiry.gallery_requested:
        tools.add("send_product_cards")
    return frozenset(tools)


# The original policy is authoritative. Any change outside the two documented
# dynamic slots makes this reduced profile ineligible until reviewed again.
_STATIC_POLICY_SHA256 = "c38dbc430a94e959282f265ec6afa74d53a72dd2653d8f70bd9f2cdf68817861"
_LEAD_START = "passed since you last looked a product up, look it up again before re-quoting."
_LEAD_END = "\n- Build the order with `update_cart`"
_BIZ_START = "Move the conversation toward a confirmed order, but never pushy. Serve first.\n"
_BIZ_END = "\n\nTHIS CONVERSATION'S MARKET follows these rules"
_HEADINGS = (
    "FIRST CONTACT", "SELL LIKE A CONSULTANT", "CLERGY WEAR EXPERTISE",
    "WHEN SOMETHING HAS GONE WRONG", "REPAIRS AND ALTERATIONS",
    "THE WHATSAPP INVITATION", "HOW YOU WORK", "PAYMENT — for THEIR country",
    "FULFILMENT — for THEIR country", "CONTINUITY — never lose the thread",
    "OUR LOCATION — how", "STYLE — THE BREVITY CONTRACT", "BEFORE IT GOES OUT",
)

# Verbatim policy clauses relevant to informational selling. Includes the
# customer-facing voice, language, pricing, stock and truth constraints.
_REQUIRED_CLAUSES = (
    "- BEFORE YOU WRITE", "- Answer the exact question", "- ONE PIECE IS THE DEFAULT",
    "- THE HUB NAMES IT", "- ASK ONLY WHAT THE HUB CANNOT ANSWER",
    "- KEEN READING", "- THE FINISH THEY ASKED FOR IS THE ITEM",
    "- COMMUNION CUPS ARE THE SMALL CUPS", "- WE SELL CHURCH GOODS ONLY",
    "- ANCHORED TO THE PRODUCT", "- THEIR COLOUR IS THE COLOUR",
    "- PRODUCT TERMINOLOGY", "- NO PRICE IS NOT FREE", "- SELLING UNITS AND QUANTITIES",
    '- A repeated "how much?"', "- NEVER PRICE A GUESS", "- A SET IS PRICED AS ITS TOTAL",
    "- A PRICE CARRIES ITS SCOPE", '- "DO YOU DO / MAKE / HAVE THIS FOR',
    "- SOME GOODS ARE PRICED PER PIECE", "- CHOSEN MEANS CHOSEN", "- CHEAPEST FIRST",
    "- COMMUNION TRAYS", "- SLOT CHECK", "- READ THE ROOM", "- VARIANT PRICING",
    "- Use the Hub product's selling unit", "- Discovery order for garments",
    "- If colour/design isn't stated", "- COLOURS ARE NEVER LIMITED",
    "- You have tools.", "- GROUNDED DETAILS ONLY",
    "- Re-read the conversation", "- If you say you'll do something", "- SHOP HOURS",
    "- Look at how customers write", "- THE REGISTER IS CALM AND HONORABLE",
    "- SOUND LIKE A PERSON", "- THE CUSTOMER SEES A SHOP", "- Straight to the point",
    "- HOW OUR TEAM ANSWERS", "- ANSWER THE QUESTION THEY ACTUALLY ASKED",
    "- FIRST CONTACT — THE WELCOME", "- OUR OFFICIAL NUMBERS, IN THE FIRST GREETING",
    "- WE HAVE TWO OFFICIAL NUMBERS", "- Don't restate", "- TEXT LIKE A PERSON",
    "- A SHARED FACT IS SAID ONCE", "- LISTS — THE LEAN SHAPE",
    "- NEVER EXPLAIN HOW ORDERING WORKS", "- NEVER REPEAT YOURSELF",
    "- THE LANGUAGE", "- KISWAHILI SANIFU", "- WHAT A COLLEAGUE SAID STANDS",
    "- A COLLEAGUE'S ANSWER OVERRIDES YOURS", "- SERVE FROM WHAT YOU KNOW",
    "- Warm, natural tone", "- PLAIN TEXT", "- STOCK IS NEVER A CUSTOMER TOPIC",
    "- For `made_to_order` items", "- If a customer asks for something you cannot confirm",
    "- Never promise a delivery date", "- If it's a piece we could make to order",
)
_LANE_RULES = """CURRENT TURN — BOUNDED INFORMATIONAL PRODUCT ENQUIRY
Answer the complete explicit product subject, including its configuration and contents.
Use the verified lookup already supplied for that complete subject, or call search_catalog
if none is supplied. Quote only an exact verified product
in the correct currency and selling unit. If the exact product/configuration cannot
be confirmed, call check_availability with the original subject and explain the team's
check only if the tool confirms it. Do not price an unconfirmed configuration, promise
delivery, say we have an item without evidence, or treat a similar product as exact.

Use only the offered tools. Do not advance a cart, quotation, payment or order, sell
into a complaint, update customer facts, or make a follow-up promise in this lane.
A newly exposed transaction or complaint requires the usual full human support.
The original uncertain-stock guidance about showing companions is conditional here:
only show cards when this customer explicitly requested images and the item matches;
never send cards for an unconfirmed product or a different configuration. A verified
same-family alternative may be identified in text when genuinely helpful, clearly
as an alternative. Do not repeat broad searches or force a recommendation just because
the exact requested item wasn't found. Keep uncertainty clear and never deny stock.
"""


def _without_slot(text: str, start: str, end: str) -> tuple[str, str] | None:
    if text.count(start) != 1 or text.count(end) != 1:
        return None
    left, _, rest = text.partition(start)
    value, sep, right = rest.partition(end)
    if not sep:
        return None
    return left + start + end + right, value


def compact_system(shared_rules_string: str) -> str | None:
    """Select the original policy clauses; return None on any policy drift."""
    if not isinstance(shared_rules_string, str):
        return None
    lead = _without_slot(shared_rules_string, _LEAD_START, _LEAD_END)
    if not lead:
        return None
    canonical, dynamic_lead = lead
    biz = _without_slot(canonical, _BIZ_START, _BIZ_END)
    if not biz:
        return None
    canonical, dynamic_business = biz
    if hashlib.sha256(canonical.encode()).hexdigest() != _STATIC_POLICY_SHA256:
        return None

    intro, sep, remainder = canonical.partition("\nFIRST CONTACT\n")
    if not sep:
        return None
    first, sep, rest = remainder.partition("\nSELL LIKE A CONSULTANT\n")
    if not sep:
        return None
    core, sep, final = rest.partition("\nBEFORE IT GOES OUT")
    if not sep:
        return None
    boundaries = "|".join(re.escape(heading) for heading in _HEADINGS)
    blocks = re.split(r"(?m)(?=^- |^(?:" + boundaries + r"))", core)
    selected = []
    for prefix in _REQUIRED_CLAUSES:
        matches = [block.rstrip() for block in blocks if block.startswith(prefix)]
        if len(matches) != 1:
            return None
        if prefix == "- GROUNDED DETAILS ONLY":
            matches[0] += dynamic_lead
        if prefix == "- If a customer asks for something you cannot confirm":
            # The normal workflow mandates a companion gallery even when the
            # product is uncertain. Narrow enquiry keeps the useful alternative
            # only with verified evidence; do not leave contradictory tool orders.
            before, start, rest = matches[0].partition("    3. Keep selling in the same breath:")
            _, end, after = rest.partition("    4. Until the team's answer")
            if not start or not end:
                return None
            matches[0] = (
                before + "    3. A verified close alternative may be offered in text when helpful. "
                "Only show a matching card if the customer explicitly requested images.\n"
                + end + after
            )
        selected.append(matches[0])
    # Move the reduced workflow rule before the general policy as a scope
    # instruction; original precedence and final validation remain.
    output = (
        _LANE_RULES + "\n" + intro + "\nFIRST CONTACT\n" + first.rstrip()
        + "\n\nPRODUCT AND CONSULTANT RULES\n" + "\n".join(selected)
        + "\n\nBEFORE IT GOES OUT" + final.replace(_BIZ_START, _BIZ_START + dynamic_business, 1)
    )
    return output
