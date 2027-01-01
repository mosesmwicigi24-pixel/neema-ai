"""The current commercial subject, distinct from referral and search history.

An identity is evidence of a discussed item, never authority to buy it or a
cached price. A customer can change the subject without choosing a variant.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from unicodedata import normalize

_log = logging.getLogger(__name__)
_TTL = 7 * 86400


def _key(channel: str, key: str) -> str:
    return f"active-product:{channel}:{key}"


async def recall(redis, channel: str, key: str) -> dict:
    if redis is None or not key:
        return {}
    try:
        raw = await redis.get(_key(channel, key))
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        _log.info("Active product context unavailable", exc_info=True)
        return {}


async def remember(redis, channel: str, key: str, state: dict) -> None:
    if redis is None or not key or not state:
        return
    try:
        ttl = 86400 if not state.get("operator_review") and state.get("source") in {
            "current_referral", "website_page", "unresolved_photo", "unresolved_customer_subject"} else _TTL
        await redis.set(_key(channel, key), json.dumps({**state, "revision": datetime.now(timezone.utc).isoformat()},
                                                       default=str), ex=ttl)
    except Exception:
        _log.info("Active product context could not be saved", exc_info=True)


def _plain(text: str) -> str:
    return " ".join(normalize("NFC", str(text or "")).casefold().split())


def _named(text: str, name: str) -> bool:
    return bool(name and re.search(r"(?<!\w)" + re.escape(_plain(name)) + r"(?!\w)", _plain(text)))


def explicitly_names(text: str, selection: dict) -> bool:
    return any(_named(text, selection.get(field) or "") for field in ("name", "sku", "variant_sku"))


def _variant_named(text: str, variant: dict) -> bool:
    if _named(text, variant.get("sku") or "") or (
            len(_plain(variant.get("label") or "")) > 2 and _named(text, variant.get("label") or "")):
        return True
    attrs = variant.get("attributes")
    values = [str(value) for value in attrs.values() if value] if isinstance(attrs, dict) else []
    return bool(values and all(_named(text, value) for value in values))


def kinds(text: str) -> set[str]:
    from app.agent.review import goods_kinds_in
    return goods_kinds_in(text)


def _qualifier_changed(text: str, current: dict) -> bool:
    from app.agent.review import finishes_of
    now = finishes_of(text)
    old = finishes_of(" ".join(str(current.get(field) or "") for field in ("name", "variant_label")))
    if now and old and not now & old:
        return True
    sizes = r"\b(?:xs|s|m|l|xl|xxl|small|medium|large|jumbo)\b"
    # Single-letter sizes need an explicit size cue, unlike full words.
    def size_words(value):
        return set(re.findall(sizes, value.casefold())) - {"s", "m", "l"} | set(
            re.findall(r"\bsize\s+([sml])\b", value.casefold()))
    old_size = size_words(str(current.get("variant_label") or current.get("name") or ""))
    new_size = size_words(text)
    return bool(old_size and new_size and not old_size & new_size)


def changed_subject(text: str, state: dict) -> bool:
    if not state:
        return False
    now = kinds(text)
    old = set(state.get("kinds") or kinds(state.get("name") or ""))
    return bool(now and old and not now <= old) or _qualifier_changed(text, state)


def _identity(row: dict, *, source: str, text: str = "", variant: dict | None = None) -> dict:
    name = str(row.get("name") or "").strip()
    if not name or not row.get("slug"):
        return {}
    state = {"name": name, "slug": row["slug"], "product_id": row.get("hub_product_id") or row.get("product_id"),
             "product_sku": row.get("sku"), "kinds": sorted(kinds(name)), "source": source}
    # A parent object with choices is not a selection of any one choice. Only
    # one uniquely identified SKU / exact full label is evidence of a variant.
    variants = row.get("variants") or []
    matches = [v for v in variants if _variant_named(text, v)]
    if variant:
        matches = [v for v in variants if v.get("variant_id") is not None
                   and v.get("variant_id") == variant.get("variant_id") and v.get("sku") == variant.get("sku")]
    if len(matches) == 1:
        v = matches[0]
        state.update(variant_id=v.get("variant_id"), variant_sku=v.get("sku"), variant_label=v.get("label") or v.get("name"))
    elif variants:
        state["variant_unselected"] = True
    return state


def from_catalogue(row: dict, *, source: str, variant: dict | None = None) -> dict:
    """A provider/referral or page focus after resolving a unique current Hub row."""
    return _identity(row, source=source, variant=variant)


def _distinct(products: list) -> list[dict]:
    return list({p["slug"]: p for p in products if isinstance(p, dict) and p.get("name") and p.get("slug")}.values())


def _exact(text: str, products: list) -> list[dict]:
    # Longest exact name first prevents matching a parent name nested in a
    # different named product. An independent second item remains ambiguous.
    matches = [p for p in _distinct(products) if _named(text, p["name"]) or _named(text, p.get("sku") or "")]
    matches.sort(key=lambda p: -len(p["name"]))
    return [p for i, p in enumerate(matches) if not any(_named(q["name"], p["name"]) for q in matches[:i])]


def resolve_turn(text: str, previous: dict, *, selection: dict | None = None, candidates: list | None = None,
                 has_photo: bool = False) -> dict:
    """Inbound evidence only; a switch without a unique item clears the old lock."""
    if selection and previous.get("operator_review") and not explicitly_names(text, selection):
        selection = None
    if selection:
        state = _identity(selection, source="explicit_option", text=text)
        if selection.get("variant_id") is not None and selection.get("variant_sku"):
            state.update(variant_id=selection["variant_id"], variant_sku=selection["variant_sku"],
                         variant_label=selection.get("variant_label"))
        return state
    exact = _exact(text, candidates or [])
    if previous.get("operator_review") and len(exact) != 1:
        return previous
    if previous.get("referral_unverified") and len(exact) != 1 and not has_photo and not kinds(text):
        return previous
    if len(exact) == 1:
        if exact[0].get("slug") == previous.get("slug") and not _qualifier_changed(text, previous):
            return previous
        return _identity(exact[0], source="explicit_name", text=text)
    current_kinds = kinds(text)
    switch = changed_subject(text, previous)
    old_kinds = set(previous.get("kinds") or ())
    if (previous.get("slug") and previous.get("variant_id") is not None and switch
            and not has_photo and (not current_kinds or current_kinds <= old_kinds)):
        # The customer changed a variant of the current item, not the cart.
        # Do not keep a variant when its size/colour no longer matches.
        from app.agent.review import finishes_of
        finishes = finishes_of(text)
        parent_finishes = finishes_of(previous.get("name") or "")
        if not finishes or not parent_finishes or finishes & parent_finishes:
            return {**{key: value for key, value in previous.items() if key not in
                       ("variant_id", "variant_sku", "variant_label", "revision")},
                    "variant_unselected": True, "source": "explicit_variant_change"}
    if len(exact) > 1 or switch or (current_kinds and not previous) or has_photo:
        # A new photo can depict another product. It must be resolved before
        # reusing an earlier product, even if its caption only says "this".
        return {"kinds": sorted(current_kinds or (old_kinds if switch and not has_photo else set())),
                "source": "unresolved_photo" if has_photo else "unresolved_customer_subject"}
    return previous or {}


def after_reply(current: dict, text: str, reply: str, products: list, tool_log: list, *, has_photo: bool = False,
                has_referral: bool = False, verified: bool = True) -> dict:
    """Promote only customer-named or uniquely grounded discussed goods; never the search list."""
    rows = _distinct(products)
    exact = _exact(text, rows)
    target = None
    source = "explicit_name"
    if len(exact) == 1:
        target = exact[0]
    elif len(exact) > 1:
        return current if current.get("operator_review") else {"kinds": sorted(kinds(text)), "source": "unresolved_customer_subject"}
    elif current.get("operator_review") or current.get("referral_unverified"):
        return current
    elif current.get("slug"):
        target = next((p for p in rows if p["slug"] == current["slug"]), None)
        source = current.get("source") or "explicit_option"
        if target is None:
            return current
    elif verified and (kinds(text) or has_photo or has_referral):
        named = _exact(reply, rows)
        requested = kinds(text)
        if requested:
            named = [p for p in named if kinds(p["name"]) & requested]
        if len(named) == 1 and (len(rows) == 1 or requested):
            target, source = named[0], ("grounded_photo_reply" if has_photo else
                                        "current_referral" if has_referral else "grounded_subject_reply")
    if target is None:
        return current
    # The search tool returns exact, server-owned selected variant evidence.
    # Do not infer a variant from the writer's words or from a sibling row.
    variants = [entry["out"]["selected_variant"] for entry in tool_log
                if entry.get("tool") == "search_catalog" and isinstance(entry.get("out"), dict)
                and isinstance(entry["out"].get("selected_variant"), dict)
                and entry["out"]["selected_variant"].get("product_id") == (target.get("hub_product_id") or target.get("product_id"))]
    variant = variants[-1] if variants and all(v == variants[-1] for v in variants) else None
    if variant and not any(v.get("variant_id") == variant.get("variant_id") and _variant_named(text, v)
                           for v in target.get("variants") or []):
        variant = None
    new = _identity(target, source=source, text=text, variant=variant)
    if (current.get("slug") == new.get("slug") and current.get("variant_id") is not None
            and new.get("variant_unselected") and not _qualifier_changed(text, current)):
        new.update({field: current[field] for field in ("variant_id", "variant_label", "variant_sku") if field in current})
        new.pop("variant_unselected", None)
    return new or current


def context_note(state: dict) -> str:
    if not state:
        return ""
    if state.get("operator_review"):
        return ("CURRENT SUBJECT: a colleague cleared the earlier product identification. Ask for the exact item "
                "or variant before quoting or sending its product link; vague replies and former offers do not resolve it.")
    if state.get("referral_unverified"):
        return ("CURRENT SUBJECT: the new advertisement has no verified exact Hub product. Ask which item the customer "
                "means before quoting it; do not repeat the earlier product or price.")
    if state.get("slug"):
        identity = str(state.get("name"))
        if state.get("variant_label"):
            identity += " / " + str(state["variant_label"])
        identifier = state.get("variant_sku") or state.get("product_sku") or state.get("slug")
        variant = " Exact variant still unselected; ask if required." if state.get("variant_unselected") else ""
        return (f"CURRENT PRODUCT SUBJECT: {identity} (catalogue identifier {identifier}). "
                "Use this item for follow-up price, quantity, stock, photo and currency questions; search it fresh. "
                "A newer explicit customer product takes precedence. This is product context, never order consent." + variant)
    subject = ", ".join(state.get("kinds") or []) or "new item/photo"
    return (f"CURRENT SUBJECT: {subject}; exact product is not confirmed. Identify from the current customer's words "
            "or photo and Hub; do not revert to a historical post or catalogue candidate. Clarify only if necessary.")
