"""Interpret catalogue words using current Hub identities and aliases."""
from __future__ import annotations

import re


def canonical(text: str | None, catalog: list[dict] | None = None) -> str:
    """Translate an unambiguous whole alias using the supplied Hub rows.

    No alias can replace an explicitly named product, and a shared alias
    remains unresolved. Without catalogue evidence the input stays intact.
    """
    out = text or ""
    if not catalog or not out:
        return out
    from app.core.vernacular import fold
    normalized = fold(out)
    terms: dict[str, set[str]] = {}
    for row in catalog:
        name = row.get("name")
        if not name:
            continue
        aliases = [*(row.get("aliases") or []), *(row.get("translated_names") or [])]
        for alias in aliases:
            key = fold(str(alias)).strip()
            if len(key) >= 3:
                terms.setdefault(key, set()).add(name)
    if any(fold(str(row.get("name") or "")).strip() == normalized.strip()
           for row in catalog):
        return out
    names = terms.get(normalized.strip(), set())
    return next(iter(names)) if len(names) == 1 else out


def unique_alias_in(text: str, catalog: list[dict]) -> str | None:
    """A specific multiword Hub alias in a longer product enquiry."""
    from app.core.vernacular import fold
    normalized = fold(text)
    matches = []
    for row in catalog:
        name = row.get("name") or ""
        if name and re.search(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)", normalized):
            return None
        for alias in row.get("aliases") or []:
            key = fold(str(alias)).strip()
            if len(key.split()) > 1 and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", normalized):
                matches.append((len(key), name))
    if not matches:
        return None
    longest = max(length for length, _ in matches)
    names = {name for length, name in matches if length == longest}
    return next(iter(names)) if len(names) == 1 else None


def hub_terms(catalog: list[dict] | None = None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(row["name"].casefold() for row in catalog or [] if row.get("name")))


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
        "specific": r"\b\d[\d,]*\s*(?:pcs?|pieces?|wafers?)\b",
        "stay": "Use the current Hub pack rows and prices. Keep accessories separate.",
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
        "stay": "Show each matching Hub tray in price order. Keep bread trays separate.",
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
        "stay": "Show each matching Hub tray in price order. Keep bread trays separate.",
    },
    {
        # Owner, 2026-09-25: "Holy Communion Cups" without the word chalice
        # are the SMALL cups the tray holds — plastic, silver (stainless),
        # glass, pre-packed — cheapest first, and never a chalice.
        "name": "communion cups",
        "asked": (
            r"(?:holy\s*)?communion\s+cups?",
            r"^cups?$",
            r"cups?\s+(?:for|of)\s+(?:the\s+)?(?:holy\s+)?communion",
            r"vikombe\s+vya\s+ushirika",
        ),
        "include": r"\bcups?\s*$",
        "exclude": r"chalice|paten|tray|set|stack",
        "specific": r"\b(?:gold(?:en)?|silver|plastic|glass|pre-?packed|prepacked|sealed|stainless|steel|metal)\b",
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
    from app.core.catalog_metadata import facts, selling_unit
    metadata = facts(row or {})
    if metadata.get("family_key"):
        _, units = selling_unit(row or {})
        return str(metadata.get("family_name") or metadata["family_key"]) if units and units > 1 else ""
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


def range_for(query: str | None, catalog: list[dict] | None = None) -> dict | None:
    """The RANGE a customer's words ask about, or None when they name one
    member (or nothing in the table).

    "how much is that holy communion set"  -> the trays-and-sets range
    "communion trays"                       -> the range
    "silver communion tray"                 -> None (one hub row: search it)
    "chalice"                               -> None
    """
    text = query or ""
    from app.core.catalog_metadata import facts
    from app.core.vernacular import fold

    normalized = " ".join(re.findall(r"[^\W_]+", fold(text)))
    declared = {}
    for row in catalog or []:
        metadata = facts(row)
        key = metadata.get("family_key")
        if not key:
            continue
        terms = [metadata.get("family_name"), *(metadata.get("family_aliases") or [])]
        for term in terms:
            if not term:
                continue
            phrase = " ".join(re.findall(r"[^\W_]+", fold(term)))
            match = re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", normalized)
            if not match:
                continue
            extra = set((normalized[:match.start()] + " " + normalized[match.end():]).split())
            family_rows = [r for r in catalog if facts(r).get("family_key") == key]
            names = [set(re.findall(r"[^\W_]+", fold(r.get("name") or ""))) for r in family_rows]
            # A word specifying a single member is an item search, not a family
            # request. A phrase with conversational or quantity words still
            # resolves to the family.
            if extra and names and any(extra & words for words in names) and not all(extra & words for words in names):
                continue
            declared[key] = metadata.get("family_name") or key
    if len(declared) == 1:
        key, name = next(iter(declared.items()))
        return {"family_key": key, "name": name}
    for pattern, rng in _RANGE_ASKED:
        match = pattern.search(text)
        if match and not re.search(rng["specific"], text, re.IGNORECASE):
            # An additional descriptor that occurs in Hub names narrows an
            # otherwise generic range. New finishes and materials require no
            # list of supported finishes in this module.
            extra = set(re.findall(r"[^\W_]+", fold(text[:match.start()] + " " + text[match.end():])))
            if extra and catalog:
                members = range_members(rng, catalog)
                names = [set(re.findall(r"[^\W_]+", fold(p.get("name") or ""))) for p in members]
                if names and any(extra & n for n in names) and not all(extra & n for n in names):
                    return None
            # "a bowl for the communion wafers" is the bowl, not the bread
            if rng.get("one_product") and re.search(rng["exclude"], text, re.IGNORECASE):
                continue
            return rng
    return None


def range_members(rng: dict, catalog: list[dict]) -> list[dict]:
    """The hub rows in this range, CHEAPEST FIRST by the hub's KES price
    (unpriced rows last, in catalogue order) — the order the owner sells in."""
    from app.core.catalog_metadata import facts
    if rng.get("family_key"):
        rows = [p for p in catalog if facts(p).get("family_key") == rng["family_key"]]
    else:
        inc = re.compile(rng["include"], re.IGNORECASE)
        exc = re.compile(rng["exclude"], re.IGNORECASE)
        rows = []
        for p in catalog:
            name = p.get("name") or ""
            if inc.search(name) and not exc.search(name):
                rows.append(p)

    def _price(p: dict) -> tuple[int, float]:
        try:
            v = float(p.get("price") or 0)
        except (TypeError, ValueError):
            v = 0.0
        return (0, v) if v > 0 else (1, 0.0)

    return sorted(rows, key=_price)
