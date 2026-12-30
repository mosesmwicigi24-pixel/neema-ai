"""Resolve Hub-maintained product relationships against the current catalogue."""
from __future__ import annotations

from app.core.catalog_metadata import facts


def _by_id(catalog: list[dict]) -> dict:
    return {str(row["hub_product_id"]): row for row in catalog if row.get("hub_product_id")}


def _priced(row: dict | None) -> bool:
    try:
        return bool(row and float(row.get("price") or 0) > 0)
    except (TypeError, ValueError):
        return False


def related(row: dict | None, catalog: list[dict] | None, relationship: str,
            limit: int = 8) -> list[dict]:
    if not row or not catalog:
        return []
    index = _by_id(catalog)
    found = []
    for link in facts(row).get("related_products") or []:
        if link.get("relationship") != relationship:
            continue
        target = index.get(str(link.get("product_id")))
        if target is not None and target is not row and _priced(target) and target not in found:
            found.append(target)
    return found[:limit]


def goes_with(row: dict | None, catalog: list[dict] | None, limit: int = 3) -> list[dict]:
    return related(row, catalog, "companion", limit)


def included_items(row: dict | None, catalog: list[dict] | None) -> list[dict]:
    if not row or not catalog:
        return []
    index = _by_id(catalog)
    out = []
    for link in facts(row).get("included_items") or []:
        target = index.get(str(link.get("product_id")))
        quantity = link.get("quantity")
        if target is not None and target is not row and isinstance(quantity, int) and quantity > 0:
            out.append({"row": target, "quantity": quantity})
    return out


def part_of_set(row: dict | None, catalog: list[dict] | None) -> dict | None:
    if not row or not catalog or not row.get("hub_product_id"):
        return None
    matches = [
        candidate for candidate in catalog
        if candidate is not row and _priced(candidate)
        and any(str(link.get("product_id")) == str(row["hub_product_id"])
                for link in facts(candidate).get("included_items") or [])
    ]
    return min(matches, key=lambda p: float(p["price"])) if matches else None


def pieces_priced(set_row: dict | None, catalog: list[dict] | None) -> list[dict]:
    return [
        {"piece": item["row"]["name"], "row": item["row"], "quantity": item["quantity"]}
        for item in included_items(set_row, catalog) if _priced(item["row"])
    ]
