"""Read optional catalogue facts and quantities from Hub rows.

A selling unit is the unit charged by Hub. A pack's physical piece count is
separate. Missing metadata remains unknown; it is never derived from price.
"""
from __future__ import annotations

import re

from app.core import money

_NUMBER = r"(?:[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,5})"
_PIECES = r"(?:pcs?|pieces?|units?)"
_PAYMENT_AMOUNT = re.compile(r"(?:[$€£]|\b(?:USD|KES|KSH|ZMW|EUR|GBP)\s*)\s*\d[\d,.]*|\b\d[\d,.]*\s*(?:USD|KES|KSH|ZMW|EUR|GBP|dollars?|shillings?)\b", re.I)
_MEASURE = re.compile(r"\b\d[\d,.]*\s*(?:ml|cl|litres?|liters?|cm|mm|kg|grams?|inches?|inch|oz)\b", re.I)


def facts(row: dict) -> dict:
    metadata = row.get("catalog_metadata")
    return metadata if isinstance(metadata, dict) else {}


def selling_unit(row: dict) -> tuple[str, int | None]:
    metadata = facts(row)
    unit = str(metadata.get("selling_unit") or row.get("unit") or "").strip()
    units = metadata.get("units_per_sale")
    if isinstance(units, int) and not isinstance(units, bool) and units > 0:
        return unit, units
    if unit.casefold() in {"piece", "each", "per piece"}:
        return unit, 1
    if unit:
        return unit, None
    # Only explicit count/price scope from the Hub's own product copy.
    name = str(row.get("name") or "")
    description = " ".join(str(row.get(field) or "") for field in ("description", "full_description"))
    pack = re.search(rf"\b(?:pack of\s*)?({_NUMBER})\s*{_PIECES}\b", name, re.I)
    if pack:
        return "pack", int(pack.group(1).replace(",", ""))
    if re.search(r"\b(?:sold|priced|available)\s+individually\b|\bper piece\b", description, re.I):
        return "piece", 1
    scope = re.search(r"\b(?:sold|priced|available)\s+per\s+(\w+)\b", description, re.I)
    if scope and scope.group(1).casefold() in {w.rstrip("s").casefold() for w in name.split()}:
        return scope.group(1).casefold(), 1
    return "", None


def requested_quantity(messages: tuple | list, catalog: list[dict], *, context_messages: tuple | list = ()) -> tuple[int, str] | None:
    """Accept one explicit positive quantity grounded in the customer's words.

    A count before a named product noun is a count of that product; a count
    explicitly followed by pcs/pieces is a physical piece count.
    """
    nouns = set()
    for row in catalog:
        name = str(row.get("name") or "").split(" — ", 1)[0]
        for word in re.findall(r"[^\W\d_]+", name.casefold()):
            if len(word) >= 4 or word == "cup":
                nouns.add(word)
                nouns.add(word.rstrip("s"))
    pattern = re.compile(
        rf"(?<![\d,.])({_NUMBER})(?![\d,.])\s*(?:x\s+|×\s+)?({_PIECES}|[^\W\d_]+)",
        re.I,
    )
    # Earlier customer words supply ambiguity context only; a previous
    # quantity cannot be carried forward as fresh commercial consent.
    tray_context = any(re.search(r"\b(?:trays?|treys?|sinia)\b", str(message), re.I)
                       for message in (*messages, *context_messages))
    cup_count = re.compile(rf"\b({_NUMBER})\s+(?:(?:[\w-]+)\s+){{0,2}}cups?\b", re.I)
    extra_count = re.compile(rf"\b(?:({_NUMBER})\s+(?:extra|additional|spare)\s+(?:\w+\s+)?cups?"
                             rf"|(?:extra|additional|spare)\s+({_NUMBER})\s+(?:\w+\s+)?cups?"
                             rf"|({_NUMBER})\s+(?:\w+\s+)?cups?\s+(?:extra|additional|spare))\b", re.I)
    found = set()
    for message in messages:
        text = _MEASURE.sub(" ", _PAYMENT_AMOUNT.sub(" ", str(message)))
        # Trays often include cups. A basket giving both counts does not say
        # whether the cup figure is the total needed or the extras to buy.
        # Only an expressly additional count is safe to price as extra cups.
        extras = {int(next(group for group in m.groups() if group).replace(",", ""))
                  for m in extra_count.finditer(text)}
        if extras:
            text = re.sub(r"(?<=\d)\s+(?:extra|additional|spare)\s+(?=(?:\w+\s+)?cups?\b)", " ", text, flags=re.I)
        for match in pattern.finditer(text):
            qty = int(match.group(1).replace(",", ""))
            noun = match.group(2).casefold()
            if "cup" in nouns and tray_context and cup_count.match(text, match.start()) and qty not in extras:
                continue
            if re.fullmatch(_PIECES, noun, re.I):
                found.add((qty, "pieces"))
            elif noun in nouns or noun.rstrip("s") in nouns:
                found.add((qty, "selling_units"))
    return next(iter(found)) if len(found) == 1 else None


def quantity_terms(row: dict, price, request: tuple[int, str] | None) -> dict:
    if not request or not isinstance(price, (int, float)) or price <= 0:
        return {}
    quantity, scope = request
    unit, units = selling_unit(row)
    result = {"requested_quantity": quantity, "requested_quantity_scope": scope}
    if scope == "selling_units" and units and units > 1 and unit.casefold() == "pack":
        return {**result, "quantity_status": "Confirm whether the requested quantity is packs or individual pieces."}
    if scope == "pieces":
        if not units:
            # An actual Hub row carries one selling-unit price, but without
            # pack metadata its piece conversion cannot be guaranteed.
            return {**result, "quantity_status": "Confirm the selling unit and pieces per unit with the team before quoting a piece total."}
        if quantity % units:
            return {**result, "quantity_status": "Requested pieces do not divide exactly into the Hub selling unit. Confirm the pack quantity."}
        quantity //= units
    return {**result, "quantity": quantity, "selling_unit": unit or "selling unit",
            "line_total": money.exact(price * quantity)}
