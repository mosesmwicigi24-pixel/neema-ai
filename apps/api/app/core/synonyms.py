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


def _normalized(text: str | None) -> str:
    from app.core.vernacular import fold
    return " ".join(re.findall(r"[^\W_]+", fold(text)))


def _family_terms(row: dict) -> set[str]:
    from app.core.catalog_metadata import facts
    metadata = facts(row)
    if not metadata.get("family_key"):
        return set()
    return {term for value in [metadata.get("family_name"), *(metadata.get("family_aliases") or [])]
            if value and (term := _normalized(str(value)))}


def _match(term: str, text: str):
    return re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text) if term else None


def one_product_family(row: dict | None) -> str:
    """A Hub-declared family of packs, with an evidenced physical piece count."""
    from app.core.catalog_metadata import facts, selling_unit
    row = row or {}
    metadata = facts(row)
    unit, units = selling_unit(row)
    if metadata.get("family_key") and unit.casefold() == "pack" and units and units > 1:
        return str(metadata.get("family_name") or metadata["family_key"])
    return ""


# These are grammatical constructions, independent of the catalogue. A subject
# that precedes a purpose phrase is not automatically the family mentioned in
# that phrase. Customer requests such as "looking for ..." are still supported.
_REQUEST_WORDS = frozenset((
    "a", "an", "the", "i", "we", "you", "us", "they", "please", "kindly",
    "can", "could", "would", "do", "does", "is", "are", "it", "how", "much",
    "what", "which", "look", "looking", "search", "searching", "ask", "asking",
    "quote", "quotation", "price", "prices", "cost", "order", "need", "want",
    "buy", "pay", "shop", "shopping", "available", "availability", "delivery",
    "give", "send", "show", "me", "have", "to", "of", "pcs", "pieces", "units",
))
_PURPOSE_PREFIX = re.compile(r"\b(?:for|with|holding|contains?|includes?)\s+(?:serving\s+|holding\s+|carrying\s+)?(?:(?:the|your|a|our)\s+)?$")


def _purpose_reference(text: str, start: int) -> bool:
    prefix = text[:start]
    relation = _PURPOSE_PREFIX.search(prefix)
    if not relation:
        return False
    subject = prefix[:relation.start()].split()
    return any(word not in _REQUEST_WORDS and not word.isdigit() for word in subject)


def _specific_identity(text: str, term: str, hit, family_key: str, catalog: list[dict]) -> bool:
    """A more specific Hub name or alias wins over a family mention."""
    from app.core.catalog_metadata import facts
    for row in catalog:
        name = _normalized(row.get("name"))
        if name and (named := _match(name, text)):
            if name == term or len(name) > len(term):
                return True
            # Another named item is the subject of a reference, such as an
            # accessory used with this family. Short names within the family
            # phrase are not evidence of a competing product.
            if facts(row).get("family_key") != family_key and named.end() <= hit.start():
                return True
        for alias in [*(row.get("aliases") or []), *(row.get("translated_names") or [])]:
            alias_term = _normalized(str(alias))
            if len(alias_term) <= len(term) or not _match(alias_term, text):
                continue
            return True
    return False


def _named_pack(text: str, hit, rows: list[dict]) -> bool:
    from app.core.catalog_metadata import selling_unit
    if not rows or not all(one_product_family(row) for row in rows):
        return False
    # A count attached directly to a declared pack family identifies a pack
    # size if that size really exists. "1000 pieces of ..." is a quantity ask.
    before = re.search(r"(\d[\d, ]*)\s*(?:pcs?|pieces?|units?)\s*$", text[:hit.start()])
    after = re.match(r"\s*(\d[\d, ]*)\s*(?:pcs?|pieces?|units?)\b", text[hit.end():])
    count = before or after
    if not count:
        return False
    digits = re.sub(r"\D", "", count.group(1))
    if len(digits) > 9:
        return False
    value = int(digits)
    return any(selling_unit(row)[1] == value for row in rows)


def one_product_ruled_out(row: dict | None, text: str, catalog: list[dict]) -> bool:
    """Reject a pack identity used only as the purpose of an accessory."""
    if not row or not one_product_family(row):
        return False
    normalized = _normalized(text)
    from app.core.catalog_metadata import facts
    family_key = facts(row).get("family_key")
    return any(_purpose_reference(normalized, hit.start()) or
               _specific_identity(normalized, term, hit, family_key, [p for p in catalog if facts(p).get("family_key") != family_key])
               for term in _family_terms(row) if (hit := _match(term, normalized)))


def range_for(query: str | None, catalog: list[dict] | None = None) -> dict | None:
    """Resolve a family or named subset exclusively from current Hub metadata.

    The family name selects its member rows. An alias may be declared on a
    subset of those rows; a longer, specific alias takes precedence over a
    broad family term. Competing families and specific products are not
    silently converted to a range. Missing metadata supplies no family.
    """
    from app.core.catalog_metadata import facts
    if not catalog:
        return None
    text = _normalized(query)
    if not text:
        return None
    matches = {}
    for row in catalog:
        metadata = facts(row)
        key = metadata.get("family_key")
        if not key:
            continue
        for term in _family_terms(row):
            if hit := _match(term, text):
                matches[(key, term)] = (hit, metadata.get("family_name") or key)
    if not matches:
        return None
    # Related items in a purpose clause do not compete with the requested
    # family (a carrier for a consumable is still the carrier).
    purpose_starts = [hit.start() for hit, _ in matches.values() if _purpose_reference(text, hit.start())]
    if purpose_starts:
        first_purpose = min(purpose_starts)
        prefix = text[:first_purpose]
        relation = _PURPOSE_PREFIX.search(prefix)
        if relation:
            text = prefix[:relation.start()].strip()
            matches = {k: v for k, v in matches.items() if v[0].end() <= len(text)}
    if not matches:
        return None
    longest = max(len(term) for _, term in matches)
    best = [(key, term, hit, name) for (key, term), (hit, name) in matches.items() if len(term) == longest]
    if len(best) != 1:
        return None
    key, term, hit, name = best[0]
    # An independently mentioned family is ambiguous, even when shorter.
    if any(other_key != key and not (hit.start() <= other_hit.start() and other_hit.end() <= hit.end())
           for (other_key, _), (other_hit, _) in matches.items()):
        return None
    result = {"family_key": key, "name": name, "term": term}
    members = range_members(result, catalog)
    if not members or _purpose_reference(text, hit.start()) or _specific_identity(text, term, hit, key, catalog):
        return None
    if _named_pack(text, hit, members):
        return None
    # A modifier known to uniquely describe one member is a product request;
    # the ordinary name/alias search can disambiguate it. Do not guess a range.
    extra = set((text[:hit.start()] + " " + text[hit.end():]).split())
    member_names = [set(_normalized(row.get("name")).split()) for row in members]
    if extra and any(extra & words for words in member_names) and not all(extra & words for words in member_names):
        return None
    return result


def range_members(rng: dict | None, catalog: list[dict]) -> list[dict]:
    """Only current rows declaring the family and, if supplied, its alias."""
    from app.core.catalog_metadata import facts
    if not rng or not rng.get("family_key"):
        return []
    term = rng.get("term")
    rows = [row for row in catalog if facts(row).get("family_key") == rng["family_key"]
            and (not term or term in _family_terms(row))]

    def _price(row: dict) -> tuple[int, float]:
        try:
            value = float(row.get("price") or 0)
        except (TypeError, ValueError):
            value = 0.0
        return (0, value) if value > 0 else (1, 0.0)

    return sorted(rows, key=_price)
