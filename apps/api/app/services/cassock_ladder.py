"""Send a separately priced upgrade suggestion from Hub relationships.

The existing monthly throttle and feature switch are retained for the
follow-up. The Hub controls the available upgrades and their contents.
"""
from __future__ import annotations

import re

from app.core.config import settings
from app.core.companions import related
from app.core.catalog_metadata import facts

LADDER_TTL = 30 * 24 * 3600
_SET_RE = re.compile(r"\b(?:sets?|kit|full\s+outfit|complete)\b", re.IGNORECASE)


def _key(channel: str, contact: str) -> str:
    return f"ladder:cassock:{channel}:{contact}"


def is_single_cassock(row: dict | None) -> bool:
    """Legacy name retained for callers; the row must have an explicit upgrade."""
    if not row:
        return False
    return any(link.get("relationship") == "upgrade" for link in facts(row).get("related_products") or [])


def applies(seen: list[dict], user_text: str, reply: str) -> bool:
    from app.agent.review import money_figures
    if not reply or not money_figures(reply) or _SET_RE.search(reply) or _SET_RE.search(user_text or ""):
        return False
    candidates = [row for row in seen or [] if is_single_cassock(row)]
    return len(candidates) == 1 and str(candidates[0].get("name") or "").casefold() in reply.casefold()


def message(catalog: list[dict], ctx, *, swahili: bool = False, bold: bool = True) -> str | None:
    from app.agent.tools import _fmt_price, _to_display
    from app.services.post_catalog import set_components

    seen = [row for row in getattr(ctx, "seen_products", []) if is_single_cassock(row)]
    if len(seen) != 1:
        return None
    options = related(seen[0], catalog, "upgrade", 3)
    out = []
    for row in options:
        price = _to_display(row.get("price_kes") or row.get("price"), ctx,
                            row.get("price_usd"), row.get("prices"))
        if not price or price <= 0:
            continue
        contents = ", ".join(set_components(row, catalog))
        name = row["name"]
        line = f"• *{name} — {_fmt_price(price, ctx.currency)}*"
        if contents:
            line += f": {contents}"
        out.append(line)
    if not out:
        return None
    lead = "Pia tuna chaguo hizi:" if swahili else "We also have these options:"
    question = "Ungependa ipi?" if swahili else "Which option would you like?"
    text = "\n".join([lead, *out, question])
    return text if bold else text.replace("*", "")


async def follow_up(redis, *, channel: str, contact: str, catalog: list[dict], ctx,
                    user_text: str, reply: str) -> str | None:
    if not settings.cassock_ladder or not applies(getattr(ctx, "seen_products", []) or [],
                                                  user_text, reply):
        return None
    from app.agent.voice import looks_swahili
    text = message(catalog, ctx, swahili=looks_swahili(user_text or ""),
                   bold=(channel == "whatsapp" and not str(contact).startswith("web_")))
    if not text:
        return None
    if redis is not None:
        try:
            if not await redis.set(_key(channel, contact), "1", ex=LADDER_TTL, nx=True):
                return None
        except Exception:
            return None
    return text
