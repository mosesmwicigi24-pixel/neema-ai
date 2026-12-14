"""Campaigns with real windows (owner, 2026-12-14).

`services/promotions` holds ONE offer by day. A reel can be published under
several campaigns over a year, so each campaign here carries:

  · a start and an end INSTANT, with the timezone it was declared in
    ("until midnight on the 31st, Nairobi time" is 21:00 UTC);
  · the products, or the exact variants, it covers (or a category, or all);
  · where it applies: markets (country codes) and channels, empty = everywhere;
  · how it behaves beside another offer.

THE OVERLAP RULE, explicit: offers never stack. Of the campaigns that apply to
one variant for one customer right now, an "exclusive" campaign wins over any
"best" one; among campaigns of the same kind the higher `priority` wins, then
the larger percentage, then a free delivery, then the one approved first.
Exactly one offer — or none — comes out.

Eligibility is computed from the row EVERY time, never cached: ending a
campaign (status "ended" or its end passing) stops it on every linked reel at
once. The arithmetic stays promotions.offer_price (Decimal, half-up).
"""
from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from app.services import promotions

STATUSES = ("draft", "approved", "ended")
SCOPES = ("all", "category", "products", "variants")
STACKING = ("best", "exclusive")


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _low(xs) -> set[str]:
    return {str(x).strip().lower() for x in (xs or []) if str(x).strip()}


def local_instant(value, tz: str, *, end: bool = False) -> datetime:
    """An instant from what staff typed: an ISO datetime (with or without an
    offset) or a bare date — a start date means its first moment, an end date
    its LAST moment (an offer "until the 31st" works on the 31st), in `tz`."""
    zone = ZoneInfo(tz or "Africa/Nairobi")
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=zone)
    s = str(value or "").strip()
    if not s:
        raise ValueError("a campaign needs a start and an end")
    if len(s) == 10:
        d = date.fromisoformat(s)
        return datetime.combine(d, time.max if end else time.min, tzinfo=zone)
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=zone)


def as_dict(row) -> dict:
    """A campaign row in the plain shape everything else reads."""
    return {
        "id": str(row.id), "code": row.code, "name": row.name, "offer": dict(row.offer or {}),
        "starts_at": _aware(row.starts_at).isoformat(), "ends_at": _aware(row.ends_at).isoformat(),
        "timezone": row.timezone, "scope": row.scope, "skus": list(row.skus or []),
        "variant_skus": list(row.variant_skus or []), "categories": list(row.categories or []),
        "markets": list(row.markets or []), "channels": list(row.channels or []),
        "priority": int(row.priority or 0), "stacking": row.stacking, "status": row.status,
        "revision": int(row.revision or 1),
        "approved_at": _aware(row.approved_at).isoformat() if row.approved_at else None,
        "ended_at": _aware(row.ended_at).isoformat() if row.ended_at else None,
    }


def validate(body: dict) -> dict:
    """What a campaign must say before it can be saved. Strict: a malformed
    campaign is refused, never half-saved."""
    name = str(body.get("name") or "").strip()[:120]
    if not name:
        raise ValueError("a campaign needs a name")
    offer = dict(body.get("offer") or {})
    pct = offer.get("percent")
    if pct not in (None, ""):
        try:
            pct = int(pct)
        except (TypeError, ValueError):
            raise ValueError("percent must be a whole number")
        if not (1 <= pct <= promotions.MAX_PERCENT):
            raise ValueError(f"percent must be 1-{promotions.MAX_PERCENT}")
        offer["percent"] = pct
    else:
        offer.pop("percent", None)
    offer["free_delivery"] = bool(offer.get("free_delivery"))
    if not offer.get("percent") and not offer["free_delivery"]:
        raise ValueError("an offer needs a percentage off, a free delivery, or both")
    offer["terms"] = str(offer.get("terms") or "").strip()[:400]
    tz = str(body.get("timezone") or "Africa/Nairobi")
    try:
        ZoneInfo(tz)
    except Exception:
        raise ValueError(f"unknown timezone {tz!r}")
    starts = local_instant(body.get("starts_at"), tz)
    ends = local_instant(body.get("ends_at"), tz, end=True)
    if ends <= starts:
        raise ValueError("a campaign must end after it starts")
    scope = str(body.get("scope") or "variants").lower()
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
    skus = promotions._clean_list(body.get("skus"))
    vskus = promotions._clean_list(body.get("variant_skus"))
    cats = promotions._clean_list(body.get("categories"))
    if scope == "products" and not skus:
        raise ValueError("scope 'products' needs skus")
    if scope == "variants" and not vskus:
        raise ValueError("scope 'variants' needs variant_skus")
    if scope == "category" and not cats:
        raise ValueError("scope 'category' needs categories")
    stacking = str(body.get("stacking") or "best").lower()
    if stacking not in STACKING:
        raise ValueError("stacking must be 'best' or 'exclusive'")
    return {"name": name, "offer": offer, "starts_at": starts, "ends_at": ends, "timezone": tz,
            "scope": scope, "skus": skus, "variant_skus": vskus, "categories": cats,
            "markets": [m.upper() for m in promotions._clean_list(body.get("markets"))],
            "channels": [c.lower() for c in promotions._clean_list(body.get("channels"))],
            "priority": int(body.get("priority") or 0), "stacking": stacking}


def covers(c: dict, item: dict) -> bool:
    """Does campaign `c` cover this item? `item`: {sku, variant_sku, category}."""
    scope = c.get("scope")
    if scope == "all":
        return True
    if scope == "category":
        return str(item.get("category") or "").strip().lower() in _low(c.get("categories"))
    if scope == "products":
        return str(item.get("sku") or "").strip().lower() in _low(c.get("skus"))
    if scope == "variants":
        return str(item.get("variant_sku") or "").strip().lower() in _low(c.get("variant_skus"))
    return False


def why_not(c: dict | None, item: dict, *, market: str | None, channel: str | None,
            now: datetime) -> str | None:
    """None when `c` applies to this item for this customer at `now`; else
    the reason it does not, in words staff can read."""
    if not c:
        return "no campaign"
    if c.get("status") != "approved":
        return "not approved" if c.get("status") == "draft" else "ended"
    if c.get("ended_at"):
        return "ended"
    starts, ends = datetime.fromisoformat(c["starts_at"]), datetime.fromisoformat(c["ends_at"])
    if now < starts:
        return "not started yet"
    if now > ends:
        return "expired"
    if not covers(c, item):
        return "does not cover this item"
    if c.get("markets") and (not market or market.upper() not in {m.upper() for m in c["markets"]}):
        return "not offered in this market"
    if c.get("channels") and (not channel or channel.lower() not in _low(c["channels"])):
        return "not offered on this channel"
    return None


def _rank(c: dict) -> tuple:
    o = c.get("offer") or {}
    return (1 if c.get("stacking") == "exclusive" else 0, int(c.get("priority") or 0),
            int(o.get("percent") or 0), 1 if o.get("free_delivery") else 0)


def choose(campaigns: list[dict], item: dict, *, market: str | None, channel: str | None,
           now: datetime) -> dict | None:
    """The ONE offer for this item now, by the overlap rule above, or None."""
    live = [c for c in campaigns if why_not(c, item, market=market, channel=channel, now=now) is None]
    if not live:
        return None
    live.sort(key=lambda c: c.get("approved_at") or "9999")   # approved first wins a tie
    live.sort(key=_rank, reverse=True)                          # stable: the tie order holds
    return live[0]


def legacy(c: dict | None) -> dict | None:
    """The app-settings campaign (services/promotions) in this shape, so the
    one offer the owner already runs is judged by the same rule."""
    if not c:
        return None
    tz = "UTC"                                  # promotions counts days in UTC
    starts = local_instant(c.get("starts_on") or "2000-01-01", tz)
    ends = local_instant(c["ends_on"], tz, end=True)
    scope = {"all": "all", "category": "category", "products": "products"}[c["scope"]]
    return {"id": "legacy", "code": "legacy", "name": c["name"],
            "offer": {"percent": c["percent"], "free_delivery": False, "terms": ""},
            "starts_at": starts.isoformat(), "ends_at": ends.isoformat(), "timezone": tz,
            "scope": scope, "skus": c.get("skus") or [], "variant_skus": [],
            "categories": c.get("categories") or [], "markets": [], "channels": [],
            "priority": 0, "stacking": "best", "status": "approved", "revision": 1,
            "approved_at": None, "ended_at": None}


def offer_price(c: dict | None, price):
    """The offer's price for `price` (Decimal, half-up), or the price itself
    when the offer takes nothing off."""
    pct = int(((c or {}).get("offer") or {}).get("percent") or 0)
    if not pct:
        return price
    return promotions.offer_price({"percent": pct}, price)


async def load(db, *, include_ended: bool = False) -> list[dict]:
    """Every campaign that could apply (approved, not ended), or all of them
    for staff tracing an old enquiry."""
    from sqlalchemy import select
    from app.models.product_record import SalesCampaign
    q = select(SalesCampaign)
    if not include_ended:
        q = q.where(SalesCampaign.status == "approved", SalesCampaign.ended_at.is_(None))
    return [as_dict(r) for r in (await db.execute(q.order_by(SalesCampaign.starts_at))).scalars().all()]
