"""SAID ONCE — what this customer has already been told (audit, 2026-11-05).

Mama Beth was told what the Bishop's set comes with three times, because
every turn re-derived it from scratch: the search row says "comes with …",
the post context says it, the set rule says it — and nothing remembered that
she had already heard it. The owner: "if we say a set has a cassock, a shirt,
a collar, stole, cinch belt, then we cannot be repeating every time."

This module keeps, per conversation, the facts a reply has already carried —
a set's contents, a price, our address, our payment lines — and hands the
next turn one short note: refer by name, do not re-list, a price again only
if they ask. The search tool marks a set row whose contents were already told.
It records from the reply that actually went out and never changes a reply.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from app.core.config import settings

_log = logging.getLogger("neema.said_once")

TTL = 14 * 86400
MAX_FACTS = 24
_ADDRESS_RE = re.compile(r"sonalux|moi\s+avenue", re.I)


def _key(channel: str, key: str) -> str:
    # The previous format could mark a partially-described set as complete
    # and had no currency on price records. Never use those old entries to
    # suppress details; let them expire naturally (no production backfill).
    return f"said:v2:{channel}:{key}"


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def _payment_tails() -> list[str]:
    tails = []
    for raw in (settings.official_mpesa_numbers, settings.official_airtel_numbers):
        for n in str(raw or "").split(","):
            d = _digits(n)
            if len(d) >= 9:
                tails.append(d[-9:])
    return tails


def _contains_phrase(text: str, phrase: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(phrase.casefold()) + r"(?!\w)", text))


def set_key(row: dict, components: list[str], catalog: list | None = None) -> str | None:
    """Stable key for the current complete set, not just the product slug.

    A changed Hub set must be explained again. Declared metadata cannot be
    treated as complete when a component row is absent from the evidence.
    """
    from app.core.catalog_metadata import facts
    from app.services.post_catalog import set_components

    slug = str(row.get("slug") or "").strip()
    declared = facts(row).get("included_items") or []
    if not slug or not components or row.get("variants"):
        return None
    if declared and (not catalog or len(components) != len(declared)):
        return None
    strict_components = set_components(row, catalog, strict=True)
    if sorted(c.casefold() for c in strict_components) != sorted(c.casefold() for c in components):
        return None
    # Preserve quantities and complete names; normalization does not depend on
    # display ordering of the set. Hash only the current evidence, not the price.
    fingerprint = json.dumps(sorted(c.casefold().strip() for c in components), ensure_ascii=False)
    digest = hashlib.sha256(fingerprint.encode()).hexdigest()[:16]
    return f"set:{slug}:{digest}"


def _complete_set_contents(text: str, row: dict, catalog: list | None) -> list[str]:
    from app.services.post_catalog import set_components

    components = set_components(row, catalog, strict=True)
    if not set_key(row, components, catalog):
        return []
    # A list of component names isn't enough if they're offered separately
    # or described as excluded. An ambiguous reply remains eligible to
    # explain the set later. These checks deliberately favor missing memory
    # over hiding an important clarification.
    if re.search(r"\b(?:not\s+(?:include|included|come\s+with)|doesn't\s+include|excluding|"
                 r"except|without|separately)\b", text):
        return []
    name = str(row.get("name") or "").casefold()
    item_at = text.find(name)
    after_name = text[item_at + len(name):] if item_at >= 0 else ""
    relation = re.search(r"\b(?:comes?\s+with|includ(?:e|es|ed|ing)|consists?\s+of|"
                         r"comprises?|complete\s+with|contents)\b", text)
    if not relation and ":" not in after_name[:100]:
        return []
    # The set's own name is not evidence that it contains a named component.
    without_name = re.sub(r"(?<!\w)" + re.escape(str(row.get("name") or "").casefold())
                          + r"(?!\w)", " ", text)
    if all(_contains_phrase(without_name, component) for component in components):
        return components
    return []


def facts_in_reply(reply: str, seen: list, catalog: list | None = None,
                   currency: str = "KES") -> list[tuple[str, str]]:
    """Facts actually included in a delivered reply, tied to the evidence.

    A set is marked complete only when all its components were stated. A
    price is marked only when the amount was attached to the named product,
    agrees with current catalogue evidence, and has an explicit currency.
    """
    from app.agent import review as _rv
    from app.services.post_catalog import is_set_row

    text = " ".join((reply or "").split())
    if not text:
        return []
    out: list[tuple[str, str]] = []
    rows = _rv.products_named(text, seen)
    named_sets = [row for row in rows if is_set_row(row)]
    # When presenting two sets together the listed contents can belong to
    # either one. In the absence of item-bound content evidence, keep both
    # eligible for a future complete explanation.
    if len(named_sets) == 1:
        row = named_sets[0]
        slug, name = str(row.get("slug") or "").strip(), str(row.get("name") or "").strip()
        if slug and name and not row.get("variants"):
            components = _complete_set_contents(text.casefold(), row, catalog)
            memory_key = set_key(row, components, catalog)
            if memory_key:
                out.append((memory_key, f"{name} comes with {', '.join(components)}"))

    for claim in _rv.amount_claims(text, rows):
        row = claim["row"]
        if not row or claim["role"] not in ("item", "each") or row.get("variants"):
            continue
        slug, name = str(row.get("slug") or "").strip(), str(row.get("name") or "").strip()
        family, shown = claim["fam"], claim["v"]
        if not slug or not name or family != (currency or "").upper():
            continue
        # Do not carry a guessed conversion, amount from another market,
        # order total, deposit or customer budget forward as the item's price.
        parent_price = _rv._family_figures({**row, "bundle_rows": []})
        if any(abs(shown - value) < 0.005 for value in parent_price.get(family, ())):
            out.append((f"price:{slug}:{family}", f"{name} at {family} {_fmt(shown)}"))
    if _ADDRESS_RE.search(text):
        out.append(("address", "our shop address"))
    d = _digits(text)
    if any(t in d for t in _payment_tails()):
        out.append(("payment", "our payment lines"))
    return out


async def remember_delivered(redis, channel: str, key: str, reply: str,
                             context: dict | None) -> None:
    """Remember a provider-accepted, persisted reply; no new catalogue fetch."""
    if not context or not reply or redis is None:
        return
    try:
        await remember(redis, channel, key, facts_in_reply(
            reply, context.get("seen") or [], context.get("catalog"),
            context.get("currency") or "KES",
        ))
    except Exception as exc:
        _log.info("delivered facts skipped for %s/%s: %s", channel, key, exc)


def _fmt(v: float) -> str:
    return f"{int(v):,}" if float(v).is_integer() else f"{v:,.2f}"


async def remember(redis, channel: str, key: str, facts: list[tuple[str, str]]) -> None:
    """Record the facts a sent reply carried. Best-effort."""
    if redis is None or not facts:
        return
    k = _key(channel, key)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        for fact, label in facts[:MAX_FACTS]:
            await redis.hset(k, fact, f"{stamp}|{label}")
        await redis.expire(k, TTL)
    except Exception as exc:
        _log.info("said-once record skipped for %s/%s: %s", channel, key, exc)


async def told(redis, channel: str, key: str) -> dict[str, str]:
    """{fact key: label} — what this customer has already been told."""
    if redis is None:
        return {}
    try:
        raw = await redis.hgetall(_key(channel, key))
    except Exception:
        return {}
    out: dict[str, str] = {}
    for f, v in (raw or {}).items():
        f = f.decode() if isinstance(f, bytes) else str(f)
        v = v.decode() if isinstance(v, bytes) else str(v)
        out[f] = v.split("|", 1)[1] if "|" in v else v
    return out


def note(said: dict[str, str], currency: str | None = None) -> str:
    """The turn note: refer by name, do not re-list, a price again only if
    asked. "" when nothing has been told yet."""
    if not said:
        return ""
    sets = [v for k, v in said.items() if k.startswith("set:")]
    prices = [v for k, v in said.items() if k.startswith("price:")
              and k.count(":") >= 2 and (currency is None or k.endswith(f":{currency.upper()}"))]
    other = [v for k, v in said.items() if k in ("address", "payment")]
    parts = []
    if sets:
        parts.append("contents previously listed — if current Hub contents are unchanged, say 'the set' "
                     "and its price; list contents again if they ask or the set has changed: " + "; ".join(sets[:4]))
    if prices:
        parts.append("prices already given in their stated currency (verify against Hub for a new quote): "
                     + "; ".join(prices[:6]))
    if other:
        parts.append("already given: " + ", ".join(other))
    if not parts:
        return ""
    return ("\n\n(ALREADY TOLD THIS CUSTOMER — a shared fact is said once; refer to it by "
            "name: " + " | ".join(parts) + ")")


def set_keys(said: dict[str, str]) -> frozenset:
    return frozenset(k for k in said if k.startswith("set:"))
