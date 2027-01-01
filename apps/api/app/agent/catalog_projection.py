"""A compact *model view* over a verified catalogue search.

The original tool result and Hub product records remain available to all order,
verification and follow-up code. Only the JSON presented to the model can be
projected. A selected variant is re-read from the current Hub catalogue before
an exact price is quoted.
"""
from __future__ import annotations

from collections import Counter
import json
import re
from math import isfinite

# Keep the ordinary result for detailed requests and small searches. A broad
# discovery search needn't repeat dozens of variant IDs/prices per parent.
_MIN_VARIANTS = 8
_DETAIL_WORDS = re.compile(
    r"\d|\b(?:all|every|each|compare|comparison|list|full|exact|size|sizes|"
    r"colou?r|colou?rs|options?|variants?|sku|quote|quotation|invoice|"
    r"discount|offer|pack|pieces?|kila|zote|yote|rangi|ukubwa|bei zote|"
    r"toutes?|tous|tailles?|couleurs?|comparar|todos?|todas?|"
    r"tamanhos?|cores?)\b", re.I,
)
_POLICY_FIELDS = ("ask_next", "variant_note", "price_note", "goes_with_note", "caution")


def _identity(value) -> str:
    return " ".join(str(value or "").casefold().split())


def _variant_label(product: dict, variant: dict) -> str:
    from app.core.variants import variant_label
    return variant.get("label") or variant_label(product.get("name"), variant)


def exact_selection(catalog: list[dict], query: str, wanted: str = "") -> tuple[dict | None, dict | None, str | None]:
    """Resolve a unique exact parent/variant identity; no fuzzy SKU/label guesses.

    Explicit variant requests must identify their parent by its exact name or
    SKU (or by that same variant identity). The model cannot attach a variant
    from one product to a different product. A normal unmatched query falls
    back to the existing matching pipeline.
    """
    from app.core.hub_client import resolve_catalog_identity
    q, w = _identity(query), _identity(wanted)
    if not q:
        return None, None, "Pass the exact parent name/SKU when asking for variant details." if w else None
    parents = [p for p in catalog if q == _identity(p.get("sku"))]
    parent_name = any(q == _identity(p.get("name")) for p in catalog)
    variant_key = w or q
    variants = [(p, v) for p in catalog for v in p.get("variants") or []
                if variant_key == _identity(v.get("sku"))
                or (w or not parent_name) and variant_key == _identity(_variant_label(p, v))]
    if variants:
        if w:
            variants = [(p, v) for p, v in variants
                        if q in {_identity(p.get("name")), _identity(p.get("sku")), variant_key}]
        if len(variants) == 1 and (w or not parents):
            parent, variant = variants[0]
            parent, variant = resolve_catalog_identity(
                catalog, product_id=parent.get("hub_product_id"),
                variant_id=variant.get("variant_id"), variant_sku=variant.get("sku"))
            if parent is not None and variant is not None:
                return parent, variant, None
        return None, None, "The variant is not uniquely identified under that product. Search the exact parent, then use the exact variant SKU."
    if w:
        return None, None, "No current Hub variant matches that identifier under the selected product. Search the exact parent for its choices."
    if len(parents) == 1:
        parent, _ = resolve_catalog_identity(catalog, sku=query)
        if parent is not None:
            return parent, None, None
    if parents:
        return None, None, "That Hub SKU is not unique. Confirm the exact item with staff."
    return None, None, None


def compact_catalog_tools(shown: list[dict]) -> list[dict]:
    """Candidate-only model schema. The disabled tool list remains untouched."""
    result = []
    for tool in shown:
        if tool.get("name") != "search_catalog":
            result.append(tool)
            continue
        schema = tool["input_schema"]
        props = {**schema["properties"],
                 "detail": {"type": "string", "enum": ["auto", "full"],
                            "description": "Use full for requested comparisons, variant details or quotations. Auto may summarize."},
                 "variant": {"type": "string", "description": "Exact Hub variant SKU or complete label; set query to its exact parent name/SKU."}}
        result.append({**tool, "description": tool["description"] +
                       " Summaries give ranges and choices. Retrieve the exact variant before quoting its price or ordering.",
                       "input_schema": {**schema, "properties": props}})
    return result


def _price(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value) and value > 0


def _variant_summary(row: dict) -> dict | None:
    variants = row.get("variants") or []
    if (len(variants) < _MIN_VARIANTS or row.get("match") == "partial"
            or row.get("offer_available") or row.get("price_status") or row.get("set")
            or row.get("requested_quantity") or row.get("quantity_status")
            or not row.get("product_id") or not row.get("sku")):
        return None
    if not all(isinstance(v, dict) and v.get("sku") and v.get("variant_id")
               and _price(v.get("price")) and v.get("label") for v in variants):
        # Do not summarize unknown prices/identities or hide ambiguities.
        return None
    labels = [str(v["label"]) for v in variants]
    if len({_identity(label) for label in labels}) != len(labels):
        return None
    prefix = f"{row['name']} — "
    # Preserve the complete combinations (and reconstructable canonical label),
    # rather than suggesting an unsupported cross-product of size/finish axes.
    if all(label.startswith(prefix) for label in labels):
        choices = [label[len(prefix):] for label in labels]
        label_prefix = prefix
    else:
        choices = labels
        label_prefix = ""
    if not all(choices):
        return None
    prices = [v["price"] for v in variants]
    return {"count": len(variants), "label_prefix": label_prefix, "choice_labels": choices,
            "price_range": {"from": min(prices), "to": max(prices)},
            "selected": False}


def _mentions_option(row: dict, text: str) -> bool:
    folded = _identity(text)
    for variant in row.get("variants") or []:
        options = variant.get("options")
        values = options.values() if isinstance(options, dict) else [options]
        for value in values:
            phrase = _identity(value)
            if len(phrase) > 1 and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", folded):
                return True
    return False


def _selected_view(row: dict, selected: dict) -> dict:
    """Show exactly the selected variant. Full sibling evidence stays server-side."""
    matches = [v for v in row.get("variants") or []
               if v.get("variant_id") == selected.get("variant_id") and v.get("sku") == selected.get("sku")]
    if len(matches) != 1:
        return row
    variant = matches[0]
    exact = _price(variant.get("price"))
    row = {**row, "variants": [variant], "price": variant["price"] if exact else "",
           "variant_note": "Only this exact selected variant can be priced. Never use the parent or sibling price."}
    row.pop("price_range", None)
    row.pop("price_note", None)
    if not exact:
        row["price_status"] = "This selected variant has no current Hub price. Ask staff to confirm; never quote zero/free."
    elif row.get("unit") == "per piece":
        row["price_status"] = "Hub identifies this as one piece. Use the selected variant's per-piece price; do not invent a pack price."
    elif str(row.get("price_status") or "").startswith("no price set in the hub"):
        row.pop("price_status", None)
    # Keep per-variant offer evidence, but don't let a parent offer figure appear
    # to belong to the selected variant. Grant an offer via the existing tool.
    if row.get("offer_available"):
        offer = {k: v for k, v in row["offer_available"].items()
                 if k not in ("list_price", "offer_price", "say_when_played")}
        row["offer_available"] = offer
    return row


def _compact_policies(rows: list[dict]) -> tuple[list[dict], dict]:
    """Share only identical long text. Distinct facts stay on their rows."""
    counts = Counter(v for row in rows for field in _POLICY_FIELDS
                     if isinstance(v := row.get(field), str) and len(v) >= 80)
    policy = {value: f"@p{i}" for i, value in enumerate(
        (value for value, count in counts.items() if count >= 3), 1)}
    if not policy:
        return rows, {}
    return ([{k: policy.get(v, v) if k in _POLICY_FIELDS and isinstance(v, str) else v
              for k, v in row.items()} for row in rows],
            {ref: value for value, ref in policy.items()})


def project_search_result(out, args: dict, *, enabled: bool = True, customer_words=()):
    """Project only model input; never mutate the full search/tool evidence."""
    if not enabled or not isinstance(out, dict) or not isinstance(out.get("results"), list):
        return out
    rows = out["results"]
    if not rows or not all(isinstance(row, dict) for row in rows):
        return out
    selected = out.get("selected_variant")
    if isinstance(selected, dict):
        return {**out, "results": [_selected_view(row, selected) if row.get("product_id") == selected.get("product_id") else row
                                   for row in rows]}
    query = str(args.get("query") or "")
    customer_text = " ".join(str(word) for word in customer_words or ())
    if (args.get("detail") == "full" or args.get("variant") or out.get("quotation_note")
            or _DETAIL_WORDS.search(query + " " + customer_text)):
        return out
    projected = []
    summarized = False
    for row in rows:
        # A single/explicitly named product should already expose its details.
        summary = _variant_summary(row) if len(rows) > 1 and _identity(query) not in {
            _identity(row.get("name")), _identity(row.get("sku"))} and not _mentions_option(row, query + " " + customer_text) else None
        if summary is None:
            projected.append(row)
            continue
        candidate = {k: v for k, v in row.items() if k not in ("variants", "variant_note", "price_note")}
        candidate["price"] = ""  # unresolved parent price must not become a quote
        candidate["variant_summary"] = summary
        candidate["price_range"] = summary["price_range"]
        candidate["variant_note"] = "Provisional range only. Search this exact parent and selected variant (or detail='full') before a specific quote; do not assume all variants cost the same."
        # Avoid enlarging an unusual result whose long labels exceed the original.
        if len(json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))) < len(json.dumps(row, ensure_ascii=False, separators=(",", ":"))):
            projected.append(candidate)
            summarized = True
        else:
            projected.append(row)
    projected, policies = _compact_policies(projected)
    if not summarized and not policies:
        return out
    result = {**out, "results": projected}
    if summarized:
        result["variant_summary_note"] = (
            "For a row with variant_summary, its choices are the complete labels prefixed by label_prefix (not independent axes). "
            "Display only the range until the customer chooses; search the same parent with variant equal to the exact label/SKU or detail='full' for all exact prices."
        )
    if policies:
        result["policy_notes"] = policies
        result["policy_note"] = "A row value like @p1 refers to the identical full text in policy_notes. Follow that policy for the row."
    return result if len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) < len(json.dumps(out, ensure_ascii=False, separators=(",", ":"))) else out
