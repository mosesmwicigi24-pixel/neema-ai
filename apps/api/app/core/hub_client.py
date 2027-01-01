"""Bethany House hub client — the hub is the single source of truth for
products, prices and stock (shared by POS, website and this WhatsApp agent).

This module reads the hub's public catalogue and maps it into the shape Neema's
AI pipeline already expects, so the agent quotes live hub prices and never sells
an out-of-stock item. It carries `hub_product_id` on every line — that's what a
confirmed order will reference when it's pushed back into the hub.

Cached in Redis. A stale Hub snapshot is marked explicitly and cannot
authorize new commercial prices or orders.
"""
from __future__ import annotations

import html as _html
import json
import logging
import math
import re as _re

import httpx

from app.core.config import settings

_log = logging.getLogger("neema.hub")
_CACHE_KEY = "hub:catalog"
# Last successful load, kept for a week — the fallback that keeps product cards
# working through a hub outage (see fetch_hub_catalog).
_LAST_GOOD_KEY = "hub:catalog:last_good"
_LAST_GOOD_TTL = 7 * 24 * 3600


def _strip_html(text: str | None) -> str:
    """Hub descriptions arrive as rich text ("<p>The Bishop staff</p>") — the
    tags leaked raw into the admin catalog, the customer storefront AND the
    agent's context. Plain text everywhere: tags out, entities decoded,
    whitespace collapsed."""
    t = _re.sub(r"<[^>]+>", " ", text or "")
    return " ".join(_html.unescape(t).split())


def _price(prices_by_ccy: dict, ccy: str):
    pr = prices_by_ccy.get(ccy) or {}
    val = pr.get("sale_price") or pr.get("regular_price")
    try:
        return float(val) if val not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _all_prices(prices_list) -> dict:
    """Every currency the hub prices this item in → {code: amount}, keeping only
    real 3-letter ISO codes and POSITIVE amounts (the hub sends 0.00 duplicates
    and stray codes). Last positive wins per currency. This is the multi-currency
    source of truth the catalog quotes from — KES, USD, ZMW, and whatever's added
    next flow through automatically."""
    by: dict = {}
    for pr in (prices_list or []):
        code = (pr.get("currency_code") or "").upper()
        if not (code.isalpha() and len(code) == 3):
            continue
        # effective_price is the hub's OWN answer to "what does this cost
        # today" — window-aware, promotion-aware, and the exact number its
        # order path will charge. Reading sale_price ourselves meant honouring
        # a sale whose window had closed, and quoting 18,000 for a Preaching
        # Gown the hub then billed at 20,000. Fall back for an older hub.
        val = pr.get("effective_price")
        if val in (None, ""):
            val = pr.get("sale_price") or pr.get("regular_price")
        try:
            v = float(val) if val not in (None, "") else 0.0
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            by[code] = v
    return by


def _map_images(p: dict) -> list[dict]:
    """Ordered {url, thumb, alt} list from the hub's product images (primary
    first). Empty list when the product has no images."""
    imgs = p.get("images") or []
    out = [
        {
            "url":   im.get("image_url"),
            "thumb": im.get("thumbnail_url") or im.get("image_url"),
            "alt":   im.get("alt_text") or "",
            "primary": bool(im.get("is_primary")),
            "sort":  im.get("sort_order") or 0,
        }
        for im in imgs if im.get("image_url")
    ]
    out.sort(key=lambda i: (not i["primary"], i["sort"]))   # primary first, then sort_order
    return out


def _map_variant(v: dict) -> dict:
    """One product variant → the compact shape the agent quotes from: its own
    SKU, human name ('S / GOLD'), attributes ({Size, Colour}), and per-currency
    price. Each variant carries its OWN price — a Thurible in S is KES 9,000 but
    L is KES 15,000 — so the agent must quote the variant, not the product."""
    prices = _all_prices(v.get("prices"))
    return {
        "variant_id": v.get("id"),
        "sku":        v.get("sku") or "",
        "name":       v.get("variant_name") or "",
        "attributes": v.get("attributes") or {},
        "price_kes":  prices.get("KES"),
        "price_usd":  prices.get("USD"),
        "prices":     prices,               # full multi-currency map
        "is_default": bool(v.get("is_default")),
        # Active means selectable, not necessarily on-hand. Preserve the old
        # availability flag for legacy consumers, but use actual stock evidence
        # where it exists and explicitly mark otherwise unknown.
        "is_active": bool(v.get("is_active", True)),
        "in_stock": bool(v.get("in_stock", v.get("is_active", True))),
        "stock_verified": v.get("in_stock") is not None or v.get("available_qty") is not None,
        "available_qty": v.get("available_qty"),
    }


def _map_product(p: dict) -> dict:
    trans = p.get("translations") or []
    en = next((t for t in trans if t.get("language_code") == "en"),
              trans[0] if trans else {})
    prices = _all_prices(p.get("prices"))
    kes = prices.get("KES")
    usd = prices.get("USD")
    images = _map_images(p)
    metadata = p.get("catalog_metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    category = p.get("category") or {}
    return {
        "hub_product_id": p.get("id"),
        "uuid":           p.get("uuid"),
        "sku":            p.get("sku") or "",
        "slug":           p.get("slug") or "",
        "name":           en.get("name") or "",
        "category":       category.get("name_en") or "",
        "category_id":    category.get("id"),
        "category_slug":  category.get("slug"),
        "category_icon":  category.get("icon"),
        "category_color": category.get("color"),
        "catalog_metadata": metadata,
        "features":       p.get("features") or [],
        "catalogue_source": "hub",
        # `price` stays KES for backward-compat with the current prompt; the full
        # multi-currency map is carried so the catalog quotes each customer's own
        # money (KES / USD / ZMW / whatever the hub adds next).
        "price":          kes if kes is not None else 0.0,
        "price_kes":      kes,
        "price_usd":      usd,
        "prices":         prices,
        "unit":           metadata.get("selling_unit") or "",
        "description":    _strip_html(en.get("short_description") or en.get("description")),
        "full_description": _strip_html(en.get("description")),
        "translated_names": [t.get("name") for t in trans if t.get("name")],
        "aliases":        p.get("aliases") or [],
        "in_stock":       bool(p.get("in_stock", True)),
        "available_qty":  p.get("available_qty"),
        # Product visuals (primary first) — for the shareable catalog + inline
        # product images the agent can send in chat.
        "images":         images,
        "image_url":      images[0]["url"] if images else None,
        "thumbnail_url":  images[0]["thumb"] if images else None,
        # Order-routing: "variable" products track stock per-variant, so a bare
        # product_id fails the POS stock check. Producible (made-to-order) items
        # are pushed via production_items[] instead — no variant, no stock check.
        "product_type":   p.get("product_type") or "simple",
        "is_producible":  bool(p.get("is_producible")),
        # Per-item measurement spec [{name, unit, required}] the workshop needs
        # to PRODUCE this item — set on production items in the hub. This is the
        # source of truth for WHAT to ask a customer being measured.
        "measurements":   p.get("measurements") or [],
        # Filled in by fetch_hub_catalog for variable products (each with its own
        # price); empty for simple products.
        "variants":       [],
    }


async def _fetch_variants(client: "httpx.AsyncClient", base: str, product_id) -> list[dict] | None:
    """Current variant rows, or None when Hub could not verify them."""
    try:
        resp = await client.get(f"{base}/api/v1/products/{product_id}/variants")
        resp.raise_for_status()
        data = resp.json()
        rows = data.get("data", data) if isinstance(data, dict) else data
        return [_map_variant(v) for v in (rows or []) if v.get("is_active", True)]
    except Exception as exc:
        _log.warning("hub variants fetch failed for product %s: %s", product_id, exc)
        return None


def _apply_variant_pricing(prod: dict) -> None:
    """Give a variable product a sensible base price + range from its variants,
    so a bare quote is never 0 and the agent can say 'from KES 9,000'. The
    default variant sets the base; min/max frame the range."""
    vs = prod.get("variants") or []
    kes = [v["price_kes"] for v in vs if v.get("price_kes") is not None]
    usd = [v["price_usd"] for v in vs if v.get("price_usd") is not None]
    default = next((v for v in vs if v.get("is_default")), vs[0] if vs else None)
    # Every variant at ONE price that differs from the product's own: the
    # variant price is what an order is charged (the cart takes the variant
    # row), so it is the product's price too. The Red Apostolic Cassock read
    # KES 21,000 / $210 on the product and KES 16,400 / $170 on all 35
    # variants, and a customer was told "$210", then "$170 for that variant"
    # (owner, 2026-10-30).
    if kes and len(set(kes)) == 1 and prod.get("price_kes") not in (None, kes[0]) and default:
        _log.info("hub product %s: base KES %s ≠ every variant's KES %s — quoting the variant price",
                  prod.get("slug"), prod.get("price_kes"), kes[0])
        prod["price_kes"] = prod["price"] = kes[0]
        prod["price_usd"] = usd[0] if usd and len(set(usd)) == 1 else default.get("price_usd")
        prod["prices"] = dict(default.get("prices") or {}) or prod.get("prices")
    if default:
        if not prod.get("price_kes"):
            prod["price_kes"] = default.get("price_kes")
            prod["price"] = default.get("price_kes") or prod.get("price") or 0.0
        if not prod.get("price_usd"):
            prod["price_usd"] = default.get("price_usd")
    if kes:
        prod["price_min_kes"], prod["price_max_kes"] = min(kes), max(kes)
    if usd:
        prod["price_min_usd"], prod["price_max_usd"] = min(usd), max(usd)


async def fetch_hub_catalog(redis) -> list[dict]:
    """Read the current published Hub catalogue and its bounded cache.

    The last successful snapshot is marked stale on failure. Commercial
    consumers must require a current snapshot before using its prices.
    """
    if redis is not None:
        try:
            cached = await redis.get(_CACHE_KEY)
            if cached:
                return _relabelled(json.loads(cached))
        except Exception:  # cache miss is non-fatal
            pass

    try:
        return await _load_hub_catalog(redis)
    except Exception as exc:
        stale = await _last_good(redis)
        if stale:
            _log.warning("hub catalogue unreachable (%s) — serving the last "
                         "known-good copy (%d products)", exc, len(stale))
            return _relabelled([{**p, "catalogue_stale": True} for p in stale])
        raise


def _relabelled(items: list[dict]) -> list[dict]:
    """A cached copy carries the variant labels the rule stamped when it was
    loaded (ten minutes, or seven days for the last-good mirror); the rule
    that is deployed NOW is the one every seam must show, so a copy is
    re-labelled as it is read (core/variants — a hundred products, no cost)."""
    from app.core.variants import label_variants
    label_variants(items)
    return items


async def _last_good(redis) -> list[dict] | None:
    """The long-lived mirror of the last successful catalogue load."""
    if redis is None:
        return None
    try:
        raw = await redis.get(_LAST_GOOD_KEY)
        return json.loads(raw) if raw else None
    except Exception:
        return None


async def _load_hub_catalog(redis) -> list[dict]:
    items: list[dict] = []
    page = 1
    base = settings.hub_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        while True:
            resp = await client.get(
                f"{base}/api/v1/products",
                params={"per_page": 100, "page": page},
            )
            resp.raise_for_status()
            data = resp.json()
            for p in data.get("data", []):
                items.append(_map_product(p))
            last = data.get("last_page") or 1
            if page >= last:
                break
            page += 1

        # Variable products carry per-variant prices on a separate endpoint —
        # pull them (concurrently, bounded) so the agent can quote the right
        # size/colour, then derive each product's base price + range.
        import asyncio
        variable = [p for p in items if p.get("product_type") == "variable" and p.get("hub_product_id")]
        sem = asyncio.Semaphore(8)

        async def _load(p):
            async with sem:
                variants = await _fetch_variants(client, base, p["hub_product_id"])
                if variants is None:
                    p["variants_unavailable"] = True
                    p["variants"] = []
                    p["price"] = 0
                    p["price_kes"] = p["price_usd"] = None
                    p["prices"] = {}
                else:
                    p["variants"] = variants
            _apply_variant_pricing(p)
            # ONE name for a variant, everywhere (core/variants): the product's
            # name plus what tells the variant apart — "Straight Collar — 8 inch".
            from app.core.variants import label_variants
            label_variants([p])

        if variable:
            await asyncio.gather(*[_load(p) for p in variable])

    if not items:
        raise RuntimeError("hub returned zero products")

    if redis is not None:
        try:
            blob = json.dumps(items)
            await redis.setex(_CACHE_KEY, settings.hub_catalog_ttl, blob)
            # The safety net: survives far longer than the working cache, so a
            # hub outage never leaves Neema without photos and product links.
            await redis.setex(_LAST_GOOD_KEY, _LAST_GOOD_TTL, blob)
        except Exception:
            pass
    _log.info("hub catalogue loaded: %d products", len(items))
    return items


# ── Order push (Part B) + fulfilment relay (Loop C) ──────────────────────────
#
# A confirmed WhatsApp cart carries item lines like {name, qty, unit, sku?} but
# NOT the hub product id — the AI matches by name. We resolve each line back to a
# hub product HERE (server-authoritative) against the same cached catalogue the
# agent sold from, then create a "pending, awaiting payment" order in the hub
# under the WhatsApp outlet. No money moves: the customer pays via the hub's own
# payment link (relayed on WhatsApp by Loop C).

def _api_headers() -> dict:
    return {
        "Authorization": f"Bearer {settings.hub_api_token}",
        "Accept": "application/json",          # else the hub 302-redirects HTML
        "Content-Type": "application/json",
    }


def _norm(s) -> str:
    return " ".join(str(s or "").lower().split())


def _attr_norm(s) -> str:
    """Normalize for attribute matching: lowercase, measurement marks unified
    (19", 19-inch, 19 inches → '19 inch'), punctuation to spaces."""
    t = str(s or "").lower().replace('"', " inch ").replace("”", " inch ")
    t = _re.sub(r"\binche?s?\b", " inch ", t)
    t = _re.sub(r"[^a-z0-9]+", " ", t)
    return " ".join(t.split())


def _variant_name(p: dict, variant: dict) -> str:
    """The ONE label every seam shows (core/variants), computed here when the
    hub client has not stamped it."""
    from app.core.variants import variant_label
    return variant.get("label") or variant_label(p.get("name"), variant) or str(p.get("name") or "")


def resolve_catalog_identity(
    catalog: list[dict], *, product_id=None, sku=None, slug=None, name=None,
    variant_id=None, variant_sku=None, variant_label=None, require_variant: bool = False,
) -> tuple[dict | None, dict | None]:
    """Find one current published identity with concordant supplied keys.

    Stable identifiers must all agree. A mutable display name/label is a
    fallback only when there is no corresponding immutable identifier.
    An unresolved explicit variant must never become the parent item.
    """
    has_product_key = bool(product_id or sku or slug)
    has_variant_key = bool(variant_id or variant_sku or variant_label)
    if not (has_product_key or name or has_variant_key):
        return None, None
    matches = []
    for row in catalog or []:
        if not row.get("hub_product_id") or row.get("catalogue_stale") or row.get("variants_unavailable"):
            continue
        if product_id and str(row.get("hub_product_id")) != str(product_id):
            continue
        if sku and _norm(row.get("sku")) != _norm(sku):
            continue
        if slug and _norm(row.get("slug")) != _norm(slug):
            continue
        if not has_product_key and name and _norm(row.get("name")) != _norm(name):
            continue
        # Historical publisher records use the parent SKU in variant_sku for
        # simple products. It must match the parent and lack other variant keys.
        parent_sku_link = (not variant_id and not variant_label and variant_sku
                           and _norm(variant_sku) == _norm(row.get("sku"))
                           and not row.get("variants") and row.get("product_type") != "variable")
        if not has_variant_key or parent_sku_link:
            if not require_variant or (not row.get("variants") and row.get("product_type") != "variable"):
                matches.append((row, None))
            continue
        for variant in row.get("variants") or []:
            if not variant.get("variant_id") or not variant.get("sku") or variant.get("is_active") is False:
                continue
            if variant_id and str(variant.get("variant_id")) != str(variant_id):
                continue
            if variant_sku and _norm(variant.get("sku")) != _norm(variant_sku):
                continue
            if not (variant_id or variant_sku) and _norm(_variant_name(row, variant)) != _norm(variant_label):
                continue
            matches.append((row, variant))
    return matches[0] if len(matches) == 1 else (None, None)


def _positive(value):
    try:
        val = float(value)
        return val if math.isfinite(val) and val > 0 else None
    except (TypeError, ValueError):
        return None


def catalog_price(row: dict, currency: str, *, usd_rate=None):
    """One customer-display price for a current Hub row or exact variant.

    Respect the existing house USD rule, Hub's explicit other-currency price,
    and its existing conversion fallback. An unknown price stays unknown.
    The caller must supply the selected variant itself, with no parent prices.
    """
    from app.core.money import exact
    from app.services import fx
    from app.services.price_audit import usd_quote

    if not row or row.get("catalogue_stale") or row.get("variants_unavailable"):
        return None
    cur = str(currency or "KES").upper()
    prices = row.get("prices") or {}
    kes = _positive(row.get("price_kes")) or _positive(prices.get("KES")) or _positive(row.get("price"))
    own = _positive(prices.get(cur))
    if cur == "KES":
        return exact(kes, floor_cent=True)
    if cur == "USD":
        rate = _positive(usd_rate) or 100
        own = own or _positive(row.get("price_usd"))
        price = usd_quote(kes, own, rate)
        # usd_quote rounds to cents; preserve a positive sub-cent price.
        if price == 0 and kes:
            price = kes / rate
        return exact(price, floor_cent=True)
    if own is not None:
        return exact(own, floor_cent=True)
    rate = _positive(fx.hub_per(cur, (settings.zmw_kes_rate or 5) if cur == "ZMW" else None))
    return exact(kes / rate, floor_cent=True) if kes and rate else None


def catalog_stock(row: dict, variant: dict | None = None) -> bool | None:
    """Known stock status only. An active variant does not establish stock."""
    if not row or row.get("catalogue_stale") or row.get("variants_unavailable"):
        return None
    chosen = variant if variant is not None else row
    if chosen.get("is_active") is False:
        return False
    qty = chosen.get("available_qty")
    if qty is not None:
        try:
            value = float(qty)
            if math.isfinite(value):
                return value > 0
        except (TypeError, ValueError):
            pass
    if chosen.get("stock_verified") is False:
        return None
    status = chosen.get("in_stock")
    return status if isinstance(status, bool) else None


def resolve_hub_line(item: dict, catalog: list[dict], *, allow_unpriced: bool = False) -> dict | None:
    """Match one confirmed cart line to a hub product.

    Precedence: exact SKU → exact name → alias → substring. Returns a hub order
    line {product_id, quantity, unit_price, name, matched_by} using the hub's own
    price (source of truth), or None if nothing matched.
    """
    # A line in the customer's words ("cross and chain") lands on the hub's
    # row (Pectoral Cross) — core/synonyms is the owner's table for that.
    raw_name = item.get("name") or item.get("product") or item.get("title")
    name = _norm(raw_name)
    sku = _norm(item.get("sku"))
    qty = item.get("qty") or item.get("quantity") or 1
    try:
        qty = max(int(qty), 1)
    except (TypeError, ValueError):
        qty = 1

    def _line(p: dict, matched_by: str, variant: dict | None = None) -> dict | None:
        # Only the actual selected Hub row can authorize a new line price.
        import math
        price = (variant or {}).get("price_kes") if variant else p.get("price")
        try:
            price = float(price)
        except (TypeError, ValueError):
            price = 0
        if p.get("catalogue_stale"):
            return None
        if not math.isfinite(price) or price <= 0:
            if not allow_unpriced:
                return None
            price = 0
        return {
            "product_id": p.get("hub_product_id"),
            "quantity": qty,
            "unit_price": float(price or 0),
            "name": (_variant_name(p, variant) if variant else p.get("name")),
            "variant_sku": (variant or {}).get("sku"),
            "variant_id": (variant or {}).get("variant_id"),
            "unit_price_usd": (variant or {}).get("price_usd") if variant else p.get("price_usd"),
            # Full per-currency price map (KES/USD/ZMW/…) of the matched product
            # or variant — rides the cart line so display in ANY hub-priced
            # currency uses the hub's own figure, never a conversion.
            "prices": ((variant or {}).get("prices") if variant else p.get("prices")) or {},
            "matched_by": matched_by,
            "product_type": p.get("product_type") or "simple",
            "is_producible": bool(p.get("is_producible")),
            # Carried so a promised campaign can be matched against its scope
            # without going back to the catalogue.
            "sku": p.get("sku") or "",
            "category": p.get("category") or "",
        }

    by_sku = {_norm(p.get("sku")): p for p in catalog if p.get("sku")}
    # The storefront slug ("golden-communion-tray") is the product's third
    # name: the agent reads it off a product link. It never resolved, so the
    # same tray reached the cart by SKU and then failed by slug.
    by_slug = {_norm(p.get("slug")): p for p in catalog if p.get("slug")}
    by_name = {}
    for p in catalog:
        if p.get("name") and p.get("hub_product_id"):
            by_name.setdefault(_norm(p["name"]), []).append(p)
    # Variant lookups: a variant SKU ("COM-T-001-S-GOL") or full name ("thurible
    # s / gold") resolves to its parent product at the VARIANT's price.
    by_var_sku = {_norm(v.get("sku")): (p, v)
                  for p in catalog for v in (p.get("variants") or []) if v.get("sku")}
    by_var_name = {_norm(f"{p.get('name')} {v.get('name')}"): (p, v)
                   for p in catalog for v in (p.get("variants") or []) if v.get("name")}
    # …and by the ONE label every seam shows ("Straight Collar — 8 inch"),
    # so the agent can pass exactly what it quoted (core/variants).
    from app.core.variants import variant_label as _vlabel
    for p in catalog:
        for v in (p.get("variants") or []):
            lab = v.get("label") or _vlabel(p.get("name"), v)
            if lab:
                by_var_name.setdefault(_norm(lab), (p, v))
                by_var_name.setdefault(_norm(lab.replace("—", " ").replace("/", " ")), (p, v))

    # An already bound line must agree with the exact product and variant.
    # A stale or contradictory key must never fall back to a sibling or name.
    if item.get("hub_product_id") and item.get("product_id") and str(item["hub_product_id"]) != str(item["product_id"]):
        return None
    pid = item.get("hub_product_id") or item.get("product_id")
    explicit_variant = item.get("variant_id") or item.get("variant_sku")
    if pid or explicit_variant:
        vsku = item.get("variant_sku")
        psku = pslug = None
        if sku:
            if sku in by_slug and sku not in by_sku and sku not in by_var_sku:
                # Older carts placed the exact storefront slug in their SKU field.
                pslug = sku
            elif sku in by_sku and sku not in by_var_sku:
                psku = sku
            elif explicit_variant or sku in by_var_sku:
                if vsku and _norm(vsku) != sku:
                    # The cart may carry the actual parent SKU as well.
                    psku = sku
                else:
                    vsku = vsku or sku
            else:
                psku = sku
        known, variant = resolve_catalog_identity(
            catalog, product_id=pid, sku=psku, slug=pslug,
            variant_id=item.get("variant_id"), variant_sku=vsku,
        )
        if known is None:
            return None
        if variant is None and name and name in by_var_name and by_var_name[name][0] is known:
            selected = by_var_name[name][1]
            known, variant = resolve_catalog_identity(
                catalog, product_id=pid, variant_id=selected.get("variant_id"), variant_sku=selected.get("sku"))
            if known is None:
                return None
        return _line(known, "variant_id" if variant else "id", variant)
    if sku and (sku in by_var_sku or sku in by_sku or sku in by_slug):
        matches = []
        if sku in by_var_sku:
            pair = resolve_catalog_identity(catalog, variant_sku=sku)
            if pair[0] is not None:
                matches.append((*pair, "variant_sku"))
            else:
                return None
        if sku in by_sku:
            pair = resolve_catalog_identity(catalog, sku=sku)
            if pair[0] is not None:
                matches.append((*pair, "sku"))
            else:
                return None
        if sku in by_slug:
            pair = resolve_catalog_identity(catalog, slug=sku)
            if pair[0] is not None and not any(pair == m[:2] for m in matches):
                matches.append((*pair, "slug"))
            elif pair[0] is None:
                return None
        return _line(matches[0][0], matches[0][2], matches[0][1]) if len(matches) == 1 else None
    if name and name in by_var_name:
        exact = [(p, v) for p in catalog for v in p.get("variants") or []
                 if name in {_norm(f"{p.get('name')} {v.get('name')}"), _norm(_variant_name(p, v)),
                             _norm(_variant_name(p, v).replace("—", " ").replace("/", " "))}]
        if len(exact) != 1:
            return None
        p, v = exact[0]
        return _line(p, "variant_name", v)

    # Attribute-aware variant match: "straight collar 19 inches" names the
    # PRODUCT plus a variant's ATTRIBUTE value ("19 Inches") — but the variant
    # SKU is opaque (9C0393V3R-19) and the variant name repeats the product, so
    # neither map above hits. The live Simon thread fell through here and priced
    # the DEFAULT 8-inch variant (KES 400) for a 19-inch collar (KES 1,200);
    # a colleague had to correct it by hand. Product-name tokens plus a
    # variant's full attribute values in the customer's words = that variant,
    # at ITS price. Most attribute coverage wins; a tie between variants refuses
    # (better the base price than a coin-flip between sizes).
    if name:
        text_toks = set(_attr_norm(name).split())
        best = None
        best_cov = 0
        tie = False
        for p in catalog:
            if not p.get("hub_product_id"):
                continue
            ptoks = set(_attr_norm(p.get("name") or "").split())
            if not ptoks or not ptoks <= text_toks:
                continue
            for v in (p.get("variants") or []):
                avals = " ".join(str(x) for x in (v.get("attributes") or {}).values())
                atoks = set(_attr_norm(avals).split()) - ptoks
                if not atoks or not atoks <= text_toks:
                    continue
                if len(atoks) > best_cov:
                    best, best_cov, tie = (p, v), len(atoks), False
                elif len(atoks) == best_cov and best is not None and v is not best[1]:
                    tie = True
        if best is not None and not tie:
            return _line(best[0], "variant_attrs", best[1])

    if name and name in by_name:
        exact = by_name[name]
        return _line(exact[0], "name") if len(exact) == 1 else None
    aliases = [p for p in catalog if p.get("hub_product_id")
               and any(_norm(a) == name for a in [*(p.get("aliases") or []), *(p.get("translated_names") or [])])]
    if aliases:
        return _line(aliases[0], "alias") if len(aliases) == 1 else None
    if name:                                # substring (longest name wins)
        cands = [
            p for p in catalog
            if p.get("hub_product_id") and (name in _norm(p.get("name")) or _norm(p.get("name")) in name)
        ]
        if cands:
            cands.sort(key=lambda p: len(_norm(p.get("name"))), reverse=True)
            return _line(cands[0], "contains")
    return None


def line_identity(line: dict) -> tuple:
    """The ONE identity of a resolved hub line: (hub product id, variant id).

    A product reached by its SKU, its slug, its name or an alias is the same
    product; two variants of it are not. Without a hub id (the local fallback
    catalogue) the normalised name is all there is."""
    pid = line.get("product_id")
    if pid is None:
        return ("name", _norm(line.get("name")))
    return (pid, line.get("variant_id"))


def cart_line_identity(row: dict, catalog: list[dict]) -> tuple:
    """The identity of a line already IN the cart — re-resolved against the
    catalogue (its stored variant SKU finds the variant even when the label
    it was saved under has since changed), so an old line and a new reference
    to the same thing compare equal."""
    pid = row.get("hub_product_id")
    if pid is not None and row.get("variant_id") is not None:
        return (pid, row.get("variant_id"))
    line = resolve_hub_line(row, catalog)
    if line:
        return line_identity(line)
    return (pid, None) if pid is not None else ("name", _norm(row.get("name")))


def _merge_same_lines(lines: list[dict]) -> list[dict]:
    """One payload entry per (product, variant): a cart that somehow carries
    the same thing twice must never reach the hub as two lines."""
    out: list[dict] = []
    seen: dict = {}
    for line in lines:
        key = line_identity(line)
        if key in seen:
            _log.warning("order payload: %s appeared twice — merged into one line",
                         line.get("name"))
            seen[key]["quantity"] = int(seen[key]["quantity"]) + int(line["quantity"])
            continue
        seen[key] = line
        out.append(line)
    return out


def _is_made_to_order(line: dict) -> bool:
    """A line the hub should MAKE, not sell from stock.

    Variable products track inventory per-variant, so a bare product_id fails
    the POS stock check; when such a product is also producible it's a genuine
    made-to-order item (custom vestments — sized per order). These go through
    production_items[], which skips the stock check and needs no variant_id.
    Simple products (and non-producible ones) sell from stock via items[].
    """
    return line.get("product_type") == "variable" and bool(line.get("is_producible"))


async def _search_customer_match(wa_id: str, *, proven: bool = False) -> dict | None:
    """Find the hub customer that is the *same person* as this WhatsApp contact.

    The hub stores numbers in mixed formats (0712…, 254712…, +254712…), so we
    search by the national digits (an ILIKE that hits every format) but confirm on
    the full country-aware E.164 — so a Kenyan contact never matches a Ugandan
    number that merely shares trailing digits. Hub numbers with no country code are
    read as Kenyan (the shop's home country). Returns {id, name, phone} or None.

    `proven`: WhatsApp has delivered messages from this exact handle (see
    `services.identity.whatsapp_handle_proven`), so a wa_id the phone library
    can't validate (CI/CM pre-renumbering…) still matches the hub customer Neema
    created with it — instead of a duplicate customer on every order.
    """
    from app.core.phone import national_digits, same_number
    q = national_digits(wa_id, proven=proven) or "".join(ch for ch in wa_id if ch.isdigit())
    base = settings.hub_api_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.get(
                f"{base}/api/v1/admin/pos/customers/search",
                headers=_api_headers(),
                params={"q": q},
            )
            resp.raise_for_status()
            for c in (resp.json() or {}).get("data", []):
                if same_number(wa_id, c.get("phone"), proven=proven):
                    return {"id": c.get("id"), "name": c.get("name"), "phone": c.get("phone")}
    except Exception:
        pass  # dedupe is a nicety — fall back to new_customer
    return None


async def _find_customer_id(wa_id: str, *, proven: bool = False) -> int | None:
    """Reuse an existing hub customer by phone so repeat buyers don't duplicate."""
    match = await _search_customer_match(wa_id, proven=proven)
    return match["id"] if match else None


async def _find_customer(wa_id: str, *, proven: bool = False) -> dict | None:
    """Like `_find_customer_id` but returns {id, name, phone} of the hub match."""
    return await _search_customer_match(wa_id, proven=proven)


NOTES_MAX = 1000        # the hub's own limit on `notes` and `production_notes`


def checkout_fields(client_request_id: str | None, currency: str | None = None) -> dict:
    """What a checkout adds to the hub's pending-order body (the hub's
    validator, bethany-house PosController::createPendingOrder at 51b91b5):
    `client_request_id` (≤ 64 chars) is its idempotency key; `currency_code`
    is the currency a customer ABROAD chose — the hub refuses it for a
    customer in Kenya, so the caller decides whether to send it
    (services/checkout.billing). The hub takes no recipient or address
    field: those ride `notes`."""
    out: dict = {}
    if client_request_id:
        out["client_request_id"] = str(client_request_id)[:64]
    if currency:
        out["currency_code"] = str(currency).upper()
    return out


def fit_notes(text: str, limit: int = NOTES_MAX) -> str:
    """The hub refuses a note over its limit (422 — the whole order). Cut at
    the limit, on a word, and say it was cut."""
    t = " ".join(str(text or "").split())
    if len(t) <= limit:
        return t
    return t[:limit - 2].rsplit(" ", 1)[0] + " …"


async def push_pending_order(
    catalog: list[dict],
    *,
    wa_id: str,
    first_name: str,
    country_iso: str | None,
    items: list[dict],
    measurement_note: str = "",
    source_channel: str | None = None,
    campaign_note: str = "",
    promise: dict | None = None,
    proven: bool = False,
    client_request_id: str | None = None,
    currency: str | None = None,
    lead_note: str = "",
) -> dict:
    """Create a pending order in the hub from a confirmed WhatsApp cart.

    `client_request_id` names the checkout attempt (services/checkout): the
    hub dedupes on it, so the same id sent again returns the order it already
    made. `currency` is sent as `currency_code` — only for a customer abroad
    (the caller decides). `lead_note` (who receives the parcel and where)
    leads the order's notes, so it survives the hub's 1,000-character limit.
    """
    stock_lines, mto_lines, unmatched = [], [], []
    for it in items or []:
        line = resolve_hub_line(it, catalog)
        if not line:
            unmatched.append(it.get("name") or it.get("product") or "item")
        elif _is_made_to_order(line):
            mto_lines.append(line)
        else:
            stock_lines.append(line)

    if not stock_lines and not mto_lines:
        err = ValueError("no cart line matched a hub product")
        err.unmatched = unmatched            # type: ignore[attr-defined]
        raise err
    stock_lines = _merge_same_lines(stock_lines)
    mto_lines = _merge_same_lines(mto_lines)

    # channel='whatsapp' groups the order under the hub's "WhatsApp Orders" (and
    # tags order_type/number as WA-), while the outlet stays the fulfilling store.
    # The measurement note rides the ORDER-level notes as well: most producible
    # items are 'simple' in the hub and route via items[] (the stock path),
    # which has no per-line production_notes — the workshop must still see the
    # customer's figures whichever path the line took.
    # ── the discount this customer was promised, as MONEY ───────────────────
    # It used to travel only as a sentence in the order notes, so a customer
    # quoted 117 got a link for 130 and could pay it before anyone read the
    # note. The hub prices the line itself and applies the percentage to its
    # own figure, so Neema asserts only what she PROMISED, never the amount.
    #
    # Made-to-order lines carry no discount field in the hub's production_items,
    # so those still need a person — and the note now says which is which
    # instead of telling them to apply a discount that is already on.
    from app.services import promotions as _promo
    _pct = (promise or {}).get("percent")
    try:
        _pct = float(_pct) if _pct not in (None, "") else 0.0
    except (TypeError, ValueError):
        _pct = 0.0

    _applied = _pending = 0
    if _pct > 0:
        for line in stock_lines:
            if _promo.promise_covers(promise, line):
                line["discount_type"] = "percent"
                line["discount_value"] = _pct
                _applied += 1
        _pending = sum(1 for m in mto_lines if _promo.promise_covers(promise, m))

    if promise:
        campaign_note = _promo.applied_note(promise, _applied, _pending)

    _any_producible = bool(mto_lines) or any(l.get("is_producible") for l in stock_lines)
    # `channel` stays 'whatsapp': it is the hub's SALES BUCKET (chat), and every
    # conversational order belongs there whichever app carried it.
    # `source_channel` is the app the customer actually used — the hub has always
    # accepted whatsapp|messenger|instagram and Neema never sent it, so a
    # Messenger buyer arrived labelled WhatsApp and every contact button on the
    # order offered the wrong app.
    _src = (source_channel or "").strip().lower()
    # Facebook and Messenger are one inbox to a customer; the hub's vocabulary
    # for it is 'messenger'. Anything else we cannot name (tiktok, web) falls
    # back to whatsapp, which is the hub's default for a chat order.
    _src = {"facebook": "messenger"}.get(_src, _src)
    if _src not in {"whatsapp", "messenger", "instagram"}:
        _src = "whatsapp"
    _app = {"whatsapp": "WhatsApp", "messenger": "Messenger", "instagram": "Instagram"}[_src]
    payload = {
        "outlet_id": settings.hub_outlet_id,
        "channel": "whatsapp",
        "source_channel": _src,
        # The campaign note leads: lines are pushed at LIST price and a person
        # applies the offer, so this is the only thing standing between "Neema
        # quoted 117" and "the customer was charged 130".
        "notes": fit_notes(
            # where it goes and who receives it comes FIRST: the hub has no
            # field for it, and its notes stop at 1,000 characters
            (f"{lead_note}. " if lead_note else "")
            + (f"{campaign_note} " if campaign_note else "")
            + f"{_app} order via Neema"
            # the consultation's note rides EVERY order (delivery town, the
            # recipient, a deadline matter for stock lines too)
            + (f". {measurement_note}" if measurement_note else "")),
    }
    if stock_lines:
        payload["items"] = [
            {
                "product_id": l["product_id"], "quantity": l["quantity"],
                "unit_price": l["unit_price"],
                **({"discount_type": l["discount_type"],
                    "discount_value": l["discount_value"]}
                   if l.get("discount_type") else {}),
                # Variable stock products track inventory per-variant, so the hub
                # needs the variant_id (a bare product_id fails its stock check).
                **({"variant_id": l["variant_id"]} if l.get("variant_id") else {}),
            }
            for l in stock_lines
        ]
    if mto_lines:
        payload["production_items"] = [
            {
                "product_id": l["product_id"],
                "quantity": l["quantity"],
                "unit_price": l["unit_price"],
                **({"variant_id": l["variant_id"]} if l.get("variant_id") else {}),
                # Name carries the chosen variant (e.g. "… (L / GOLD)"); the
                # customer's figures on file ride along so the workshop starts
                # from them — staff still confirm before cutting cloth.
                "production_notes": fit_notes(f"WhatsApp order via Neema — {l['name']}. "
                                              + (measurement_note or
                                                 "Confirm size/measurements with the customer.")),
            }
            for l in mto_lines
        ]
    if country_iso:
        payload["customer_country_code"] = country_iso.upper()
    payload.update(checkout_fields(client_request_id, currency))

    customer_id = await _find_customer_id(wa_id, proven=proven)
    if customer_id:
        payload["customer_id"] = customer_id
    else:
        payload["new_customer"] = {"first_name": first_name or "WhatsApp Customer", "phone": wa_id}

    base = settings.hub_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{base}/api/v1/admin/pos/pending-order",
            headers=_api_headers(),
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()
        if client_request_id and data.get("order_id") and not data.get("public_url"):
            # The hub's answer for a request that lost a race to its twin (the
            # unique-index branch) names the order but carries NO customer
            # link. The same id asked once more takes the hub's ordinary
            # replay path, which returns it.
            again = await client.post(
                f"{base}/api/v1/admin/pos/pending-order",
                headers=_api_headers(),
                json=payload,
            )
            again.raise_for_status()
            more = again.json()
            if more.get("order_id") == data.get("order_id"):
                data = {**data, **{k: more.get(k) for k in ("public_url", "public_token", "order")
                                   if more.get(k)}}

    saved_order = data.get("order")
    return {
        "hub_order_items": saved_order.get("items") if isinstance(saved_order, dict) else None,
        "order_id": data.get("order_id"),
        "order_number": data.get("order_number"),
        "total_amount": data.get("total_amount"),
        "currency_code": data.get("currency_code"),
        # The customer's DURABLE order link. Unlike the 72-hour pay token this
        # never expires, so the link we hand a buyer still works next month.
        # Absent when the hub predates the public-token change — callers must
        # tolerate None (see _create_order).
        "public_url": data.get("public_url"),
        "public_token": data.get("public_token"),
        "lines": stock_lines,
        "production_lines": mto_lines,
        "unmatched": unmatched,
    }


async def create_production_order(
    *,
    wa_id: str,
    first_name: str,
    country_iso: str | None,
    hub_product_id: int,
    product_name: str,
    quantity: int = 1,
    unit_price: float | None = None,
    production_notes: str = "",
    proven: bool = False,
    client_request_id: str | None = None,
) -> dict:
    """Create a made-to-order production order in the hub from a reviewed
    enquiry — a single production line, with the customer's measurements carried
    in `production_notes`. Reuses an existing hub customer by phone. Raises on
    HTTP failure. Returns {order_id, order_number, total_amount, currency_code}."""
    if not hub_product_id:
        raise ValueError("hub_product_id is required to create a production order")

    payload = {
        "outlet_id": settings.hub_outlet_id,
        "channel": "whatsapp",
        "notes": f"Made-to-order via Neema — {product_name}",
        "production_items": [{
            "product_id": hub_product_id,
            "quantity": max(int(quantity or 1), 1),
            "unit_price": float(unit_price or 0),
            "production_notes": production_notes or "Confirm measurements with the customer.",
        }],
    }
    if country_iso:
        payload["customer_country_code"] = country_iso.upper()
    payload.update(checkout_fields(client_request_id))

    customer_id = await _find_customer_id(wa_id, proven=proven)
    if customer_id:
        payload["customer_id"] = customer_id
    else:
        payload["new_customer"] = {"first_name": first_name or "Customer", "phone": wa_id}

    base = settings.hub_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{base}/api/v1/admin/pos/pending-order",
            headers=_api_headers(),
            json=payload,
        )
        resp.raise_for_status()
        data = resp.json()

    return {
        "order_id": data.get("order_id"),
        "order_number": data.get("order_number"),
        "total_amount": data.get("total_amount"),
        "currency_code": data.get("currency_code"),
    }


async def fetch_payment_link(order_id: int) -> str | None:
    """The hub's customer payment page URL for an order (mints the 72h token)."""
    base = settings.hub_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{base}/api/v1/admin/orders/{order_id}/payment-link",
            headers=_api_headers(),
        )
        resp.raise_for_status()
        data = resp.json()
    return data.get("payment_url") or data.get("url")


def _f(v):
    """Best-effort float; None for blanks/garbage."""
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _map_hub_order(o: dict) -> dict:
    """One hub order → the shape Neema's CRM panel renders."""
    items = []
    for it in (o.get("items") or []):
        qty = it.get("quantity") or 0
        up = _f(it.get("unit_price")) or 0
        tp = _f(it.get("total_price"))
        items.append({
            "name":       (it.get("product_name") or it.get("name") or "").strip(),
            "qty":        qty,
            "quantity":   qty,
            "unit_price": up,
            "total":      tp if tp is not None else up * (qty or 0),
        })
    return {
        "id":             str(o.get("id")),
        "order_number":   o.get("order_number"),
        "status":         o.get("status"),
        "payment_status": o.get("payment_status"),
        "order_type":     o.get("order_type"),
        "total":          _f(o.get("total_amount")),
        "subtotal":       _f(o.get("subtotal")),
        "currency_code":  o.get("currency_code"),
        "created_at":     o.get("created_at"),
        "items":          items,
        "source":         "hub",
    }


async def fetch_customer_summary(wa_id: str, redis=None, *, proven: bool = False) -> dict | None:
    """The customer's hub record — lifetime stats + recent orders (POS, web AND
    WhatsApp), resolved by phone.

    This is the source of truth for the CRM panel's orders and the buying-rhythm
    / tier stats: Neema's local order_events only hold WhatsApp-originated sales
    and undercount a repeat buyer who also walks into the shop. Returns
    {customer_id, total_orders, total_spent, avg_order_value, last_order_date,
    orders[]}, or None when the customer can't be resolved in the hub or the hub
    is unreachable — the caller then falls back to the local order_events mirror.
    """
    key = f"hub:customer_summary:{wa_id}"
    if redis is not None:
        try:
            cached = await redis.get(key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass

    match = await _find_customer(wa_id, proven=proven)
    if not match:
        return None
    customer_id = match["id"]

    base = settings.hub_api_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{base}/api/v1/admin/customers/{customer_id}",
                headers=_api_headers(),
            )
            resp.raise_for_status()
            body = resp.json() or {}
    except Exception:
        _log.warning("hub customer summary fetch failed for %s", wa_id)
        return None

    stats = body.get("stats") or {}
    cust = body.get("customer") or {}
    orders = [_map_hub_order(o) for o in (cust.get("orders") or [])]

    summary = {
        "customer_id":     customer_id,
        "customer_name":   match.get("name"),
        "total_orders":    int(stats.get("total_orders") or 0),
        "total_spent":     _f(stats.get("total_spent")) or 0.0,
        "avg_order_value": _f(stats.get("average_order_value")) or 0.0,
        "last_order_date": stats.get("last_order_date"),
        "orders":          orders,
    }
    if redis is not None:
        try:
            await redis.setex(key, settings.hub_order_status_ttl, json.dumps(summary))
        except Exception:
            pass
    return summary


async def fetch_customer_contact(customer_id: int, verified_phones: set[str]) -> tuple[str, dict | None]:
    """Return an outcome and the permitted fields from an exact Hub customer record."""
    base = settings.hub_api_url.rstrip("/")
    if not base or not settings.hub_api_token:
        return "unavailable", None
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(f"{base}/api/v1/admin/customers/{customer_id}",
                                        headers=_api_headers())
            response.raise_for_status()
            customer = response.json()["customer"]
        if not isinstance(customer, dict) or customer.get("id") != customer_id:
            return "details_unverified", None
        # The number might have changed since the short-lived by-phone lookup.
        from app.core.phone import same_number, to_e164
        linked_user = customer.get("user")
        phones = [customer.get("phone")]
        if isinstance(linked_user, dict):
            phones.append(linked_user.get("phone"))
        if not any(same_number(number, found) for number in verified_phones
                   for found in phones if isinstance(found, str)):
            return "details_unverified", None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403):
            return "access_restricted", None
        if exc.response.status_code == 404:
            return "details_unverified", None
        _log.warning("Hub contact details request failed with status %s", exc.response.status_code)
        return "unavailable", None
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        _log.warning("Hub contact details unavailable")
        return "unavailable", None

    details = {field: customer[field] for field in
               ("customer_number", "first_name", "last_name", "email", "phone", "company")
               if isinstance(customer.get(field), str) and customer[field].strip()}
    if (phone := to_e164(details.get("phone"))):
        details["phone"] = phone
    if details.get("email", "").strip().lower().endswith("@placeholder.local"):
        details.pop("email")

    addresses = []
    stored_addresses = customer.get("addresses")
    for address in stored_addresses if isinstance(stored_addresses, list) else []:
        if not isinstance(address, dict) or address.get("address_type") not in {"shipping", "billing", "both"}:
            continue
        fields = ("address_type", "label", "address_line1", "address_line2", "city", "state_province",
                  "postal_code", "country_code")
        addresses.append({field: address[field] for field in fields
                          if isinstance(address.get(field), str) and address[field].strip()}
                         | {"is_default": address.get("is_default") is True})
    return "available", {**details, "addresses": addresses}


async def fetch_customer_orders(customer_id: int) -> list[dict] | None:
    """The orders the hub holds for ONE customer, by the hub's own customer id.

    Each is returned only when the hub's row names that same customer: an
    order with another customer_id, or none, is left out. None when the hub
    cannot be reached or answers oddly; the caller carries on without it.
    The wait is short: this feeds a staff screen that must stay usable."""
    try:
        cid = int(customer_id)
    except (TypeError, ValueError):
        return None
    if cid < 1 or not settings.hub_api_url:
        return None
    base = settings.hub_api_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            resp = await client.get(f"{base}/api/v1/admin/customers/{cid}",
                                    headers=_api_headers())
            resp.raise_for_status()
            body = resp.json() or {}
        rows = (body.get("customer") or {}).get("orders") or []
        out = []
        for o in rows:
            if not isinstance(o, dict):
                continue
            try:
                oid, owner = int(o.get("id")), int(o.get("customer_id"))
            except (TypeError, ValueError):
                continue
            if oid < 1 or owner != cid:
                continue
            out.append({**_map_hub_order(o), "hub_order_id": oid, "customer_id": owner})
        return out
    except Exception:
        _log.warning("hub customer orders fetch failed for customer %s", cid)
        return None


async def fetch_order_status(order_id: int, redis=None) -> dict | None:
    """Live status of a hub order (for "where's my order?"). Cached briefly."""
    key = f"hub:order:{order_id}"
    if redis is not None:
        try:
            cached = await redis.get(key)
            if cached:
                return json.loads(cached)
        except Exception:
            pass

    base = settings.hub_api_url.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"{base}/api/v1/admin/orders/{order_id}",
            headers=_api_headers(),
        )
        resp.raise_for_status()
        body = resp.json() or {}
        # The hub returns the order under {"order": {...}} (admin order detail);
        # tolerate a {"data": {...}} or bare-object shape too.
        o = body.get("order") or body.get("data") or body

    status = {
        "order_id": order_id,
        "order_number": o.get("order_number"),
        "status": o.get("status"),
        "payment_status": o.get("payment_status"),
        "fulfillment_status": o.get("fulfillment_status") or o.get("fulfilment_status"),
        "total_amount": o.get("total_amount") or o.get("total"),
        "currency_code": o.get("currency_code") or o.get("currency"),
    }
    if redis is not None:
        try:
            await redis.setex(key, settings.hub_order_status_ttl, json.dumps(status))
        except Exception:
            pass
    return status
