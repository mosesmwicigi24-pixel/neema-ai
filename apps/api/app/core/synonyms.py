"""The customer's words for a product the hub names differently.

The hub's own names and aliases are the intelligence for nearly every item.
This is the short, owner-declared list of everyday words that are ONE item in
the hub — applied at every seam that turns a customer's words into a hub row
(the catalogue search, the product-card matcher, the order-line resolver, the
post-caption ladders and the live-comment vocabulary), so a person asking for
a "cross and chain" or a "pendant" is guided straight to the Pectoral Cross
instead of being told we will check. The same rule that has always made a
"stainless steel tray" the Silver Communion Tray, now held in one table.

Owner, 2026-09-06: "Cross and chain, Pendant, Pectoral Cross, Pastors /
Bishops cross are all the same item. When someone enquires, you should guide
the person to the product which is in the hub."

`canonical(text)` rewrites the customer's phrases to the hub's term and leaves
everything else untouched; the seams call it on their input and match as they
always did.
"""
from __future__ import annotations

import re

# One family per hub product: the term the hub uses, then the customer's words
# for it as regular expressions (whole words; possessives, plurals and the odd
# misspelling allowed). Longer phrases first inside each family so "cross and
# chain" is read as one phrase before "chain" could be considered on its own —
# a bare "chain" is NOT a cross (the thurible swings on one).
FAMILIES: tuple[dict, ...] = (
    {
        # Owner, 2026-11-10: "What I called Apostolic is Episcopal" — the
        # large cross worn on the heavy chain is the hub's EPISCOPAL CROSS,
        # the dearer cross; the Pectoral Cross is the other, simpler one.
        "hub": "episcopal cross",
        "said": (
            r"apostolic\s+cross(?:es)?",
            r"premium\s+pectoral\s+cross(?:es)?",
        ),
    },
    {
        "hub": "pectoral cross",
        "said": (
            r"cross(?:es)?\s*(?:and|&|\+|with|na|on)\s*(?:a\s+|the\s+)?chains?",
            r"chains?\s*(?:and|&|\+|with)?\s*cross(?:es)?",
            r"cross(?:es)?\s+pendants?",
            r"pendants?\s+cross(?:es)?",
            r"neck\s+cross(?:es)?",
            r"clergy\s+cross(?:es)?",
            r"pastors?['’]?s?\s+cross(?:es)?",
            r"bishops?['’]?s?\s+cross(?:es)?",
            r"cross(?:es)?\s+for\s+(?:a\s+|the\s+)?(?:pastors?|bishops?|clergy)",
            r"pendants?",
            r"pedants?",                 # how "pendant" arrives on a phone keyboard
        ),
    },
    {
        # Owner, 2026-09-21, describing the cassock outfit: "the shirt and the
        # collar, the cassock, the signature belt and the stole" — the belt
        # worn at the waist with a cassock is the hub's CINCTURE BELT.
        "hub": "cincture belt",
        "said": (
            r"signature\s+belts?",
            r"cassock\s+belts?",
        ),
    },
    {
        # Owner, 2026-09-25: "gold trays with holes to place tot glasses" is
        # a communion tray — the tray with the holes that hold the small
        # cups. The finish word stays in front of it ("gold communion tray").
        "hub": "communion tray",
        "said": (
            r"trays?\s+with\s+(?:the\s+)?holes(?:\s+(?:to|for|that|which)\s+"
            r"(?:place|hold|carry|put|fit|holds|placing|holding)?\s*(?:the\s+)?"
            r"(?:tot\s+|small\s+|little\s+|communion\s+)?(?:glasses|cups?))?",
            r"trays?\s+(?:to|that|which)\s+(?:hold|place|carry)s?\s+(?:the\s+)?"
            r"(?:tot\s+|small\s+|little\s+|communion\s+)?(?:glasses|cups?)",
            r"trays?\s+(?:for|of)\s+(?:the\s+)?(?:tot\s+|small\s+|little\s+)?(?:glasses|cups?)",
            r"(?:communion\s+)?cups?\s+trays?",
            r"trei\s+(?:ya|za)\s+vikombe",     # Swahili: tray of cups
        ),
    },
    {
        # Owner, 2026-09-25: "when someone asks for Holy Communion Cups
        # without specifying chalice, give the plastic, stainless and glass
        # cups, not chalice cups." Tot glasses, wine cups, the small cups —
        # all the hub's communion cups. (A misspaced "holycommunion" too.)
        "hub": "communion cups",
        "said": (
            # (not a compound: a "communion cup filler" is the Refiller, a
            # "communion cup tray" a tray — the tray family, above, ran first)
            r"(?:holy\s*)?communion\s+(?:tot\s+|small\s+|little\s+)?(?:glasses|cups?)"
            r"(?!\s+(?:re)?fillers?\b|\s+trays?\b|\s+holders?\b|\s+racks?\b|\s+sets?\b)",
            r"(?:small|little|tiny)\s+cups?\s+(?:for|of)\s+(?:the\s+)?(?:holy\s+)?"
            r"(?:communion|wine|lord'?s\s+supper|ushirika)",
            r"tots?\s+glasses",
            r"tots?\s+cups?",
            r"wine\s+cups?",
            r"vikombe\s+vya\s+ushirika",       # Swahili: communion cups
        ),
    },
    {
        # The owner's words for the metal cups: stainless, steel, metal —
        # the hub's Silver Communion Cups (the same rule that makes a
        # "stainless steel tray" the Silver Communion Tray).
        "hub": "silver communion cups",
        "said": (
            r"(?:stainless(?:\s+steel)?|steel|metal(?:lic)?)\s+(?:communion\s+)?cups?",
            r"silver\s+cups?",
        ),
    },
    {
        # Owner, 2026-10-02: a "Bishop's rings" post priced the hub's plain
        # "Ring" (KES 1,500) under photos of the KES 4,500 one. The bishop's
        # ring, the episcopal ring, the apostolic ring (its storefront slug)
        # and "pete ya askofu" are the hub's BISHOPRIC RING.
        "hub": "bishopric ring",
        "said": (
            r"bishops?['’]?s?\s+rings?",
            r"episcopal\s+rings?",
            r"apostolic\s+rings?",
            r"rings?\s+(?:for|of)\s+(?:a\s+|the\s+)?bishops?",
            r"pete\s+(?:ya|za)\s+(?:askofu|maaskofu)",
        ),
    },
    {
        # "Kasoki 2 na saples" (Messenger, 2026-09-25): a surplice, as Kenyans
        # say and spell it — never a guess at something else.
        "hub": "surplice",
        "said": (
            r"surplic(?:e|es|ess)",
            r"surplis(?:e|es|i)?",
            r"saplic(?:e|es)",
            r"saplis(?:e|es|i)?",
            r"saple(?:s|ss)?",
            r"sapulis(?:i|e|es)?",
            r"sapuris(?:i|e)?",
        ),
    },
)

_COMPILED: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(r"\b(?:" + "|".join(f["said"]) + r")\b", re.IGNORECASE), f["hub"])
    for f in FAMILIES
)


def canonical(text: str | None) -> str:
    """The text with every owner-declared synonym rewritten to the hub's term.

    "Do you have cross and chain?"  -> "Do you have pectoral cross?"
    "How much is the pendant?"      -> "How much is the pectoral cross?"
    "Incense burner with chain"     -> unchanged (a chain alone is no cross)
    """
    out = text or ""
    for pattern, hub in _COMPILED:
        out = pattern.sub(hub, out)
    return out


def hub_terms() -> tuple[str, ...]:
    """The hub terms the table guides to — for tests that keep the prompt honest."""
    return tuple(f["hub"] for f in FAMILIES)


# ── A KIND of thing, priced from the cheapest up (owner, 2026-09-16) ─────────
# "How much is that Holy Communion set?" is not one hub row — it is a RANGE,
# and the owner sells a range from the humblest piece upward: "We have our
# wooden tray or aluminium tray at KES 7,000 … the Silver Communion Tray at
# KES 18,000 … the Golden Communion Tray at $220 … then the Aluminium 4-Stack
# set, then the Double Stacked Silver set." People say "I need the cheapest"
# and then climb. The live miss: three dear sets and a chalice, dearest last,
# nothing under $280. Each range says which hub rows belong to it (by the
# hub's own names), which neighbours do NOT (a chalice is a chalice), and the
# words that mean ONE member rather than the range ("silver tray" is a row).
RANGES: tuple[dict, ...] = (
    {
        # Owner, 2026-10-21: "Bread for 200pcs is 400, 500pcs is 1000, 1000pcs
        # is 1800." ONE product in three packs — the hub keeps them as three
        # rows (Communion Wafer Bread 200PCs / 500PCS, Holy Communion Bread
        # 1000 Pcs). Asked for "communion bread", every pack is offered,
        # smallest first; a named pack is that row. The hosts row (Communion
        # Hosts — 1,000 pieces) is not in the owner's list and stays out.
        "name": "communion bread",
        # These rows are ONE product in pack sizes: a post or caption naming
        # the bread but no pack is the family, priced "from" the smallest.
        "one_product": "Communion Bread",
        "asked": (
            r"(?:holy\s+)?communion\s+(?:wafer\s+)?bread",
            r"(?:communion\s+|altar\s+)?wafers?(?:\s+bread)?",
            r"altar\s+bread",
            r"mkate\s+wa\s+ushirika",
        ),
        "include": r"communion\s+(?:wafer\s+)?bread",
        "exclude": r"tray|container|plate|basket|box|bowl|holder|dish|stand|paten|ciborium|\bhosts?\b",
        # A pack named ("500 pieces", "1000pcs") is one row: the ordinary search answers.
        "specific": r"\b\d[\d,]*\s*(?:pcs?|pieces?|wafers?)\b|\b(?:200|500|1000|1,000)\b",
        "stay": ("this is the communion bread in its three packs only — 200 pieces "
                 "KES 400, 500 pieces KES 1,000, 1,000 pieces KES 1,800 (the hub's "
                 "figures); trays, plates, containers and hosts are other things"),
    },
    {
        "name": "communion trays and sets",
        # The customer's words for the range itself (whole words, plurals).
        "asked": (
            r"(?:holy\s+)?communion\s+(?:tray|set|service)s?",
            r"(?:tray|set)s?\s+(?:for|of)\s+(?:the\s+)?(?:holy\s+)?communion",
            r"(?:holy\s+)?communion\s+(?:tray\s+)?sets?",
            r"meza\s+ya\s+bwana",          # Swahili: the Lord's table
            r"ushirika\s+mtakatifu",        # Swahili: holy communion
            r"trei\s+(?:ya|za)\s+ushirika",
        ),
        # A hub row is IN the range when its name says so …
        "include": r"communion\s+(?:tray|set)|tray\s+set|stack(?:ed)?\b.*\b(?:communion|tray|set)|^\s*(?:wooden|aluminium|aluminum)\s+tray\s*$",
        # … and OUT when it is a neighbour sold on its own: cups, wafers,
        # bread, wine, hosts and every chalice. ("160 Cups" inside a SET's
        # name is the set's capacity, not a cup row — the include wins there.)
        "exclude": r"chalice|paten|wafer|bread|wine|\bhosts?\b|^\s*(?:silver|plastic|pre-?packed)\s+communion\s+cups",
        # Words that pick ONE member, so the ordinary search answers instead.
        "specific": r"\b(?:silver|gold(?:en)?|aluminium|aluminum|wooden|wood|stack(?:ed|able)?|double|four|4)\b",
        "stay": ("these are the trays and sets only; chalices, cups, wafers, bread "
                 "and wine are other things — mention one only if THEY ask for it"),
    },
    {
        # Owner, 2026-11-20: "for silver trays, give the 180 usd first" — a
        # first reply had led with the Double Stacked Silver Tray Set alone.
        # "Silver tray(s)" / "silver tray set" is the Silver Communion Tray
        # first, then the Double Stacked Silver Tray Set as the step up. The
        # Silver Bread Tray is a bread tray, not one of these.
        "name": "silver trays",
        "asked": (
            r"silver\s+trays?(?:\s+sets?)?",
            r"silver\s+communion\s+trays(?:\s+sets?)?",
        ),
        "include": r"^\s*silver\s+communion\s+tray\s*$|silver\s+tray\s+set",
        "exclude": r"bread",
        # Words that name ONE of them: the ordinary search answers.
        "specific": r"\b(?:stack(?:ed|able)?|double|bread)\b",
        "stay": ("lead with the Silver Communion Tray at its hub price; the Double "
                 "Stacked Silver Tray Set is the step up, named AFTER it and never "
                 "instead of it; the Silver Bread Tray is a bread tray — only if THEY ask"),
    },
    {
        "name": "golden trays",
        "asked": (
            r"gold(?:en)?\s+trays?(?:\s+sets?)?",
            r"gold(?:en)?\s+communion\s+trays(?:\s+sets?)?",
        ),
        "include": r"^(?=.*\bgold(?:en)?\b).*(?:\bcommunion\s+tray\b|\btray\s+set\b)",
        "exclude": r"bread|chalice|paten",
        "specific": r"\b(?:stack(?:ed|able)?|double|bread)\b",
        "stay": ("lead with the Golden Communion Tray at its hub price, then use the hub prices "
                 "of any other golden communion trays or sets; gold bread trays are a separate item"),
    },
    {
        # Owner, 2026-09-25: "Holy Communion Cups" without the word chalice
        # are the SMALL cups the tray holds — plastic, silver (stainless),
        # glass, pre-packed — cheapest first, and never a chalice.
        "name": "communion cups",
        "asked": (
            r"(?:holy\s*)?communion\s+cups?",
            r"cups?\s+(?:for|of)\s+(?:the\s+)?(?:holy\s+)?communion",
            r"vikombe\s+vya\s+ushirika",
        ),
        "include": r"^\s*(?:silver|plastic|pre-?packed|glass)\s+(?:communion\s+)?cups\s*$",
        "exclude": r"chalice|paten|tray|set|stack",
        "specific": r"\b(?:silver|plastic|glass|pre-?packed|prepacked|sealed|stainless|steel|metal)\b",
        "stay": ("these are the small communion cups only — the cups a tray holds; a "
                 "chalice, a tray and a set are other things — mention one only if "
                 "THEY ask for it (a chalice only when they SAY chalice)"),
    },
)

_RANGE_ASKED = tuple(
    (re.compile(r"\b(?:" + "|".join(r["asked"]) + r")\b", re.IGNORECASE), r)
    for r in RANGES
)


def one_product_family(row: dict | None) -> str:
    """The owner-declared product a hub row is ONE PACK of ("Communion Wafer
    Bread 200PCs" → "Communion Bread"), or "" — so a caption naming the product
    but no pack prices the family "from" its smallest pack."""
    name = (row or {}).get("name") or ""
    for r in RANGES:
        fam = r.get("one_product")
        if fam and re.search(r["include"], name, re.IGNORECASE) \
                and not re.search(r["exclude"], name, re.IGNORECASE):
            return fam
    return ""


def one_product_ruled_out(row: dict | None, text: str) -> bool:
    """True when `row` is one pack of an owner-declared product but the words
    are about one of the range's EXCLUDED things — "a bread plate for serving
    the communion bread" is the plate, never the bread."""
    name = (row or {}).get("name") or ""
    for r in RANGES:
        if r.get("one_product") and re.search(r["include"], name, re.IGNORECASE) \
                and not re.search(r["exclude"], name, re.IGNORECASE):
            return bool(re.search(r["exclude"], text or "", re.IGNORECASE))
    return False


def range_for(query: str | None) -> dict | None:
    """The RANGE a customer's words ask about, or None when they name one
    member (or nothing in the table).

    "how much is that holy communion set"  -> the trays-and-sets range
    "communion trays"                       -> the range
    "silver communion tray"                 -> None (one hub row: search it)
    "chalice"                               -> None
    """
    text = query or ""
    for pattern, rng in _RANGE_ASKED:
        if pattern.search(text) and not re.search(rng["specific"], text, re.IGNORECASE):
            # "a bowl for the communion wafers" is the bowl, not the bread
            if rng.get("one_product") and re.search(rng["exclude"], text, re.IGNORECASE):
                continue
            return rng
    return None


def range_members(rng: dict, catalog: list[dict]) -> list[dict]:
    """The hub rows in this range, CHEAPEST FIRST by the hub's KES price
    (unpriced rows last, in catalogue order) — the order the owner sells in."""
    inc = re.compile(rng["include"], re.IGNORECASE)
    exc = re.compile(rng["exclude"], re.IGNORECASE)
    rows = []
    for p in catalog:
        name = (p.get("name") or "")
        if inc.search(name) and not exc.search(name):
            rows.append(p)

    def _price(p: dict) -> tuple[int, float]:
        try:
            v = float(p.get("price") or 0)
        except (TypeError, ValueError):
            v = 0.0
        return (0, v) if v > 0 else (1, 0.0)

    return sorted(rows, key=_price)
