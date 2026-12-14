"""Durable product records: one verified answer for a reel, wherever it comes
back from (owner, 2026-12-14).

When Bethany House publishes a reel, staff register it ONCE: the exact Hub
product variant(s) it shows and an approved description of what the video
shows. A customer who later shares that reel — as a post they comment under,
a link, a VID reference or a forwarded copy of the file — is answered from
that record: no model identifies the product or interprets the video again.

    lookup(…)          the record behind a post, a URL, a VID or a file hash —
                       the library is always asked before any model;
    current_terms(…)   today's price, stock, included items, payment methods
                       and delivery, from the Hub and the approved business
                       settings — plus the ONE offer that applies now, or the
                       quote already issued to this customer;
    note(…)            the turn's block, which keeps what the reel SAID
                       (caption, overlay, speech) apart from today's terms.

A look-alike (an edited or re-encoded clip) is never a verified record: it is
a candidate for staff review (services/video_library, VIDEO_LOOKALIKE_MATCH).

Every write bumps one generation counter, so a correction, a retirement or a
withdrawal reaches every entry point (comment, shared link, inbound message)
at once: the per-entry caches are keyed by the generation.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, unquote, urlparse

from sqlalchemy import select

from app.core.config import settings

_log = logging.getLogger("neema.records")

VID_RE = re.compile(r"\bVID-[A-Z2-7]{10}\b", re.IGNORECASE)
GEN_KEY = "prodrec:gen"
CACHE_TTL = 24 * 3600
BUSINESS_TERMS_KEY = "business_terms"
PUBLISHER = "publisher"


def enabled() -> bool:
    """Customer-facing use of the records (PRODUCT_RECORDS). Registration,
    review and the audit trail work whether or not it is on."""
    return bool(settings.product_records)


# ── references ───────────────────────────────────────────────────────────────

def find_vid(text: str | None) -> str | None:
    m = VID_RE.search(text or "")
    return m.group(0).upper() if m else None


def url_key(url: str | None) -> str | None:
    """A URL reduced to what identifies the post: the Facebook post or video
    id when the URL carries one, else host + path without tracking query."""
    if not url:
        return None
    raw = str(url).strip()
    flat = raw
    for _ in range(3):
        un = unquote(flat)
        if un == flat:
            break
        flat = un
    from app.services.link_preview import _post_id_from_url, _video_id_from_url
    pid = _post_id_from_url(flat)
    if pid:
        return f"fb:post:{pid}"
    vid = _video_id_from_url(flat)
    if vid and ("facebook." in flat or "fb.watch" in flat):
        return f"fb:video:{vid}"
    try:
        u = urlparse(flat if "://" in flat else "https://" + flat)
    except Exception:
        return None
    host = (u.hostname or "").lower()
    for pre in ("www.", "m.", "web.", "mbasic.", "vm."):
        if host.startswith(pre):
            host = host[len(pre):]
    if not host:
        return None
    path = re.sub(r"/+$", "", u.path or "")
    m = re.match(r"^/(?:reel|reels|p|tv)/([A-Za-z0-9_\-]+)", path)
    if host.endswith("instagram.com") and m:
        return f"ig:{m.group(1)}"
    m = re.search(r"/video/(\d+)", path)
    if host.endswith("tiktok.com") and m:
        return f"tt:{m.group(1)}"
    q = parse_qs(u.query or "")
    keep = "".join(f"?{k}={q[k][0]}" for k in ("v", "story_fbid") if q.get(k))
    return (host + path + keep)[:300]


# ── cache ────────────────────────────────────────────────────────────────────

async def generation(redis) -> str:
    if redis is None:
        return "0"
    try:
        v = await redis.get(GEN_KEY)
        return (v.decode() if isinstance(v, bytes) else str(v)) if v else "0"
    except Exception:
        return "x"          # unknown generation: never serve from cache


async def bump(redis) -> None:
    """Invalidate every cached lookup (a correction, a retirement, a removal)."""
    if redis is None:
        return
    try:
        await redis.incr(GEN_KEY)
    except Exception:
        try:
            await redis.set(GEN_KEY, datetime.now(timezone.utc).strftime("%s%f"))
        except Exception:
            _log.warning("record cache could not be invalidated")


async def _cached(redis, key: str):
    gen = await generation(redis)
    if redis is None or gen == "x":
        return gen, None
    try:
        raw = await redis.get(f"prodrec:{gen}:{key}")
        if raw is None:
            return gen, None
        s = raw.decode() if isinstance(raw, bytes) else str(raw)
        return gen, ({} if s == "-" else json.loads(s))
    except Exception:
        return gen, None


async def _store(redis, gen: str, key: str, value: dict | None) -> None:
    if redis is None or gen == "x":
        return
    try:
        await redis.set(f"prodrec:{gen}:{key}", json.dumps(value) if value else "-",
                        ex=CACHE_TTL if value else 300)
    except Exception:
        pass


# ── the record ───────────────────────────────────────────────────────────────

def _iso(dt):
    if dt is None:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def link_dict(link) -> dict:
    return {"id": str(link.id), "product_name": link.product_name, "hub_product_id": link.hub_product_id,
            "slug": link.product_slug, "variant_id": link.variant_id, "variant_sku": link.variant_sku,
            "variant_label": link.variant_label, "includes": link.includes,
            "start_s": link.start_s, "end_s": link.end_s, "revision": link.revision}


def publication_dict(pub) -> dict:
    return {"id": str(pub.id), "platform": pub.platform, "account": pub.account,
            "post_id": pub.post_id, "url": pub.url, "published_at": _iso(pub.published_at),
            "caption": pub.caption, "campaign_id": str(pub.campaign_id) if pub.campaign_id else None,
            "revision": pub.revision}


def usable(video) -> bool:
    """May this library row answer a customer as a VERIFIED record?"""
    return (video is not None and video.origin == PUBLISHER and video.status == "active"
            and video.verified_at is not None)


async def record_for(db, video, *, publication=None, via: str) -> dict | None:
    """The verified record of a publisher video, or None when it is not one
    (not registered, retired, removed, or never approved)."""
    from app.models.product_record import VideoProductLink, VideoEvidence
    if not usable(video):
        return None
    links = (await db.execute(select(VideoProductLink).where(
        VideoProductLink.video_id == video.id, VideoProductLink.status == "active")
        .order_by(VideoProductLink.start_s.nulls_last(), VideoProductLink.created_at))).scalars().all()
    if not links:
        return None
    ev = (await db.execute(select(VideoEvidence).where(
        VideoEvidence.video_id == video.id, VideoEvidence.scope == PUBLISHER)
        .order_by(VideoEvidence.t_start.nulls_last()).limit(20))).scalars().all()
    return {"code": video.code, "video_id": str(video.id), "via": via, "title": video.title,
            "description": video.approved_description, "revision": int(video.revision or 0),
            "products": [link_dict(x) for x in links],
            "evidence": [{"kind": e.kind, "t_start": e.t_start, "t_end": e.t_end, "text": e.text}
                         for e in ev],
            "publication": publication_dict(publication) if publication is not None else None}


async def _video(db, video_id):
    from app.models.video_record import VideoRecord
    return await db.get(VideoRecord, video_id)


async def _accepted_root(db, row):
    """A file is the record itself, or a copy staff ACCEPTED as that record.
    A look-alike recorded automatically (`same_as` without acceptance) is not."""
    if row is None:
        return None
    if row.same_as and isinstance(row.file_meta, dict) and row.file_meta.get("accepted_copy_of"):
        root = await _video(db, row.same_as)
        return root if root is not None else row
    return row


async def by_sha(db, sha256: str) -> dict | None:
    from app.models.video_record import VideoRecord
    row = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == sha256))).scalar_one_or_none()
    return await record_for(db, await _accepted_root(db, row), via="file")


async def by_code(db, code: str, *, owner: str | None = None) -> dict | None:
    """A VID reference. Publisher reels answer anyone; a customer's own
    footage is never a verified record (and is not this lookup's business)."""
    from app.models.video_record import VideoRecord
    row = (await db.execute(select(VideoRecord).where(
        VideoRecord.code == (code or "").upper()))).scalar_one_or_none()
    return await record_for(db, await _accepted_root(db, row), via="vid")


async def _publication_record(db, pub, via: str) -> dict | None:
    if pub is None or pub.status != "active":
        return None
    return await record_for(db, await _video(db, pub.video_id), publication=pub, via=via)


async def by_post(db, platform: str, post_id: str) -> dict | None:
    from app.models.product_record import VideoPublication
    if not post_id:
        return None
    plats = {"facebook", "messenger"} if platform in ("facebook", "messenger") else {platform}
    pub = (await db.execute(select(VideoPublication).where(
        VideoPublication.platform.in_(plats), VideoPublication.post_id == str(post_id))
        .order_by(VideoPublication.created_at.desc()).limit(1))).scalars().first()
    if pub is None and "_" in str(post_id):
        # Graph's <page>_<post> id for a reel whose record carries the bare video id
        pub = (await db.execute(select(VideoPublication).where(
            VideoPublication.platform.in_(plats),
            VideoPublication.post_id == str(post_id).rsplit("_", 1)[1]).limit(1))).scalars().first()
    return await _publication_record(db, pub, "post")


async def by_url(db, url: str) -> dict | None:
    from app.models.product_record import VideoPublication
    key = url_key(url)
    if not key:
        return None
    pub = (await db.execute(select(VideoPublication).where(VideoPublication.url_key == key)
                            .order_by(VideoPublication.created_at.desc()).limit(1))).scalars().first()
    if pub is None and key.startswith(("fb:post:", "fb:video:")):
        rec = await by_post(db, "facebook", key.split(":", 2)[2])
        return {**rec, "via": "url"} if rec else None
    return await _publication_record(db, pub, "url")


async def lookup(redis, *, sha256: str | None = None, code: str | None = None,
                 post: tuple[str, str] | None = None, url: str | None = None,
                 db=None) -> dict | None:
    """The verified record behind any one reference, cache first (keyed by
    the record generation), then the database. None when there is none. Never
    raises; a database that cannot be reached is None, never a guess."""
    if sha256:
        key = f"sha:{sha256}"
    elif code:
        key = f"vid:{code.upper()}"
    elif post:
        key = f"post:{post[0]}:{post[1]}"
    elif url:
        key = f"url:{url_key(url)}"
    else:
        return None
    gen, hit = await _cached(redis, key)
    if hit is not None:
        return hit or None

    async def go(s):
        if sha256:
            return await by_sha(s, sha256)
        if code:
            return await by_code(s, code)
        if post:
            return await by_post(s, post[0], post[1])
        return await by_url(s, url)
    try:
        if db is not None:
            rec = await go(db)
        else:
            from app.database import AsyncSessionLocal
            async with AsyncSessionLocal() as s:
                rec = await go(s)
    except Exception as exc:
        _log.info("record lookup failed (%s): %s", key, exc)
        return None
    await _store(redis, gen, key, rec)
    return rec


# ── today's terms ────────────────────────────────────────────────────────────

def find_rows(link: dict, catalog: list[dict]) -> tuple[dict | None, dict | None]:
    """The Hub product row and the exact variant row for a link."""
    row = None
    for p in catalog or []:
        if link.get("hub_product_id") and str(p.get("hub_product_id")) == str(link["hub_product_id"]):
            row = p
            break
    if row is None and link.get("slug"):
        row = next((p for p in catalog or [] if (p.get("slug") or "") == link["slug"]), None)
    if row is None:
        row = next((p for p in catalog or []
                    if (p.get("name") or "").strip().lower() == (link.get("product_name") or "").strip().lower()),
                   None)
    if row is None:
        return None, None
    variant = None
    if link.get("variant_sku") or link.get("variant_id"):
        for v in row.get("variants") or []:
            if (link.get("variant_sku") and v.get("sku") == link["variant_sku"]) or \
                    (link.get("variant_id") and str(v.get("variant_id")) == str(link["variant_id"])):
                variant = v
                break
    return row, variant


def _price_in(prices: dict, currency: str):
    v = (prices or {}).get(currency.upper())
    return v if isinstance(v, (int, float)) and v > 0 else None


def parse_business_terms(raw) -> dict:
    try:
        d = json.loads(raw) if isinstance(raw, (str, bytes)) and raw else (raw or {})
    except Exception:
        return {}
    return d if isinstance(d, dict) else {}


def _for_market(rows, market: str | None) -> list[dict]:
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        mk = {str(m).upper() for m in (r.get("markets") or [])}
        if not mk or (market and market.upper() in mk):
            out.append(r)
    return out


def current_terms(link: dict, catalog: list[dict], *, campaigns: list[dict], business: dict,
                  currency: str = "KES", market: str | None = None, channel: str | None = None,
                  publication: dict | None = None, quote: dict | None = None,
                  now: datetime | None = None) -> dict:
    """Today's verified terms for one linked variant. Anything that cannot be
    verified is named in `gaps` — never filled in from a caption or a video."""
    from app.services import campaign_book as cb
    now = now or datetime.now(timezone.utc)
    gaps: list[str] = []
    row, variant = find_rows(link, catalog)
    out: dict = {"product": link.get("product_name"), "variant": link.get("variant_label"),
                 "sku": link.get("variant_sku"), "currency": currency.upper(), "gaps": gaps}
    if row is None:
        gaps.append("the product is not in today's Hub catalogue")
        return out
    if (row.get("variants") or link.get("variant_id")) and variant is None:
        gaps.append(f"the variant {link.get('variant_label') or link.get('variant_sku')} is no longer in the Hub")
        return out
    prices = (variant or {}).get("prices") or row.get("prices") or {}
    price = _price_in(prices, currency)
    if price is None:
        gaps.append(f"no Hub price in {currency.upper()}")
    out["price"] = price
    stock = (variant if variant is not None else row).get("in_stock")
    out["in_stock"] = bool(stock) if stock is not None else None
    out["made_to_order"] = bool(row.get("is_producible"))
    if row.get("available_qty") is not None and variant is None:
        out["available_qty"] = row.get("available_qty")
    if stock is None:
        gaps.append("stock is not stated in the Hub")
    out["includes"] = link.get("includes") or None
    # The ONE offer: the publication's own campaign when it still applies,
    # else any approved campaign that applies now, else none.
    item = {"sku": row.get("sku"), "variant_sku": (variant or {}).get("sku") or link.get("variant_sku"),
            "category": row.get("category")}
    offer, offer_from = None, None
    pub_cid = (publication or {}).get("campaign_id")
    if pub_cid:
        mine = next((c for c in campaigns if c.get("id") == pub_cid), None)
        why = cb.why_not(mine, item, market=market, channel=channel, now=now)
        if why is None:
            offer, offer_from = mine, "the post's campaign"
        else:
            out["post_campaign_not_applied"] = why
    if offer is None:
        offer = cb.choose(campaigns, item, market=market, channel=channel, now=now)
        offer_from = "an approved campaign" if offer else None
    if offer is not None:
        o = offer.get("offer") or {}
        out["offer"] = {"name": offer.get("name"), "campaign_id": offer.get("id"),
                        "percent": o.get("percent"), "free_delivery": bool(o.get("free_delivery")),
                        "terms": o.get("terms") or "", "ends_at": offer.get("ends_at"),
                        "timezone": offer.get("timezone"), "from": offer_from}
        if price is not None and o.get("percent"):
            out["offer"]["price"] = cb.offer_price(offer, price)
    pays = [p for p in _for_market(business.get("payment_methods"), market) if p.get("active", True)]
    if pays:
        out["payment_methods"] = [str(p.get("name")) for p in pays if p.get("name")]
    else:
        gaps.append("accepted payment methods are not set for this market")
    dl = _for_market(business.get("delivery"), market)
    if dl:
        # the most specific (market-named) row first
        dl.sort(key=lambda r: 0 if r.get("markets") else 1)
        out["delivery"] = str(dl[0].get("terms") or "").strip() or None
    if not out.get("delivery"):
        gaps.append("delivery terms are not set for this market")
    if quote:
        out["quote"] = quote
    return out


# ── the customer's confirmed quote ───────────────────────────────────────────

def quote_dict(q) -> dict:
    return {"id": str(q.id), "product": q.product_name, "variant": q.variant_label, "sku": q.variant_sku,
            "quantity": q.quantity, "amount": str(q.amount), "currency": q.currency,
            "included": q.included, "shipping_terms": q.shipping_terms,
            "valid_until": _iso(q.valid_until), "issued_at": _iso(q.issued_at), "source": q.source}


async def quote_for(db, owner: str, link: dict, *, now: datetime | None = None) -> dict | None:
    """The latest confirmed quote this customer holds for this exact variant
    (or product, when the link has no variant). A quote that stated its own
    validity is honoured until then; one that stated none is kept as issued —
    what the business does with an old commitment is its own policy."""
    from app.models.product_record import CustomerQuote
    now = now or datetime.now(timezone.utc)
    q = select(CustomerQuote).where(CustomerQuote.owner == owner, CustomerQuote.status == "confirmed")
    if link.get("variant_sku"):
        q = q.where(CustomerQuote.variant_sku == link["variant_sku"])
    else:
        q = q.where(CustomerQuote.product_name == link.get("product_name"))
    row = (await db.execute(q.order_by(CustomerQuote.issued_at.desc()).limit(1))).scalars().first()
    if row is None:
        return None
    d = quote_dict(row)
    if row.valid_until is not None:
        vu = row.valid_until if row.valid_until.tzinfo else row.valid_until.replace(tzinfo=timezone.utc)
        d["lapsed"] = vu < now
    return d


# ── the turn's block ─────────────────────────────────────────────────────────

_FINISH = ("gold", "golden", "silver", "bronze", "brass", "black", "white", "red", "blue",
           "purple", "green", "maroon", "cream")


def _money(amount, currency: str) -> str:
    from app.core import money as m
    try:
        return m.fmt(amount, currency)
    except Exception:
        return f"{currency} {amount:,.2f}" if isinstance(amount, (int, float)) else f"{currency} {amount}"


def _at(s) -> str:
    if s is None:
        return ""
    s = float(s)
    return f"{int(s // 60)}:{int(s % 60):02d}"


def _toks(text: str) -> set[str]:
    out = set()
    for w in re.findall(r"[a-z]+", (text or "").lower()):
        w = "gold" if w == "golden" else w
        out.add(w[:-1] if len(w) > 4 and w.endswith("s") else w)
    return out


def which_product(record: dict, question: str | None) -> tuple[list[dict], str]:
    """The products the customer's words could mean, and why. One → that one.
    Several, with nothing in the question to tell them apart → ask.

    A product is named by a word of its name or variant that the OTHER
    products on the reel do not share ("chalice" beside "tray"; "gold"
    beside "silver")."""
    prods = record.get("products") or []
    if len(prods) <= 1:
        return prods, ""
    q = _toks(question or "")
    words = [_toks(f"{p.get('product_name') or ''} {p.get('variant_label') or ''}") for p in prods]
    named = []
    for i, p in enumerate(prods):
        others = set().union(*(w for j, w in enumerate(words) if j != i))
        own = {w for w in words[i] - others if len(w) >= 3}
        if own & q:
            named.append(p)
    if len(named) == 1:
        return named, ""
    return prods, "ambiguous"


def finish_conflict(product: dict, question: str | None) -> str | None:
    """The customer names a finish the verified variant is not ("the gold
    one" under a reel of the silver tray): say so, never re-price silently."""
    asked = {w.replace("golden", "gold") for w in re.findall(r"[a-z]+", (question or "").lower())
             if w in _FINISH}
    have = {w.replace("golden", "gold") for w in re.findall(
        r"[a-z]+", f"{product.get('variant_label') or ''} {product.get('product_name') or ''}".lower())
            if w in _FINISH}
    if asked and have and not (asked & have):
        return f"they mention {'/'.join(sorted(asked))}, but this reel shows the {'/'.join(sorted(have))} one"
    return None


def note(record: dict, terms: list[dict], *, question: str | None = None) -> str:
    """The block a turn reads. What the reel said is HISTORY; today's terms
    come from the Hub; a gap is named, never filled."""
    chosen, ambiguity = which_product(record, question)
    lines = [f"\n\nOUR VERIFIED RECORD for this {('post' if record.get('via') in ('post', 'url') else 'video')} "
             f"({record['code']}, approved by our team — do not re-identify it):"]
    if record.get("description"):
        lines.append(f'  What the video shows: "{record["description"][:500]}"')
    pub = record.get("publication") or {}
    if pub.get("caption"):
        lines.append(f'  Its caption when published{" on " + pub["published_at"][:10] if pub.get("published_at") else ""} '
                     f'(HISTORY — any price, offer or promise in it is NOT today\'s): "{pub["caption"][:300]}"')
    shown = {t.get("sku") or t.get("product"): t for t in terms}
    if ambiguity:
        names = "; ".join(
            f"{p['product_name']}" + (f" — {p['variant_label']}" if p.get("variant_label") else "")
            + (f" (at {_at(p['start_s'])})" if p.get("start_s") is not None else "") for p in chosen)
        lines.append(f"  This reel shows SEVERAL products: {names}. Their message does not say which one — "
                     "ask which item they mean before giving any price.")
    for p in chosen:
        t = shown.get(p.get("variant_sku") or p.get("product_name")) or {}
        label = p["product_name"] + (f" — {p['variant_label']}" if p.get("variant_label") else "")
        bits = [f"  · {label}" + (f" (SKU {p['variant_sku']})" if p.get("variant_sku") else "")]
        clash = finish_conflict(p, question)
        if clash:
            bits.append(f"    CHECK: {clash} — confirm which they mean; never price the other one from this reel.")
        if p.get("includes"):
            bits.append(f"    Comes with: {p['includes'][:300]}")
        if ambiguity:
            lines.extend(bits)
            continue
        if t.get("quote") and not t["quote"].get("lapsed"):
            qd = t["quote"]
            bits.append(f"    ALREADY QUOTED to this customer on {str(qd.get('issued_at'))[:10]}: "
                        f"{_money(float(qd['amount']), qd['currency'])}"
                        + (f" for {qd['quantity']}" if int(qd.get('quantity') or 1) > 1 else "")
                        + (f", including {qd['included']}" if qd.get("included") else "")
                        + (f", shipping: {qd['shipping_terms']}" if qd.get("shipping_terms") else "")
                        + (f", valid until {qd['valid_until'][:10]}" if qd.get("valid_until") else "")
                        + " — honour this exact quote.")
        if t.get("price") is not None:
            price_line = f"    Today's Hub price: {_money(t['price'], t['currency'])}"
            o = t.get("offer")
            if o and o.get("price") is not None:
                price_line += (f"; with the {o['name']} offer ({o['percent']}% off, until "
                               f"{str(o.get('ends_at'))[:16].replace('T', ' ')} {o.get('timezone') or ''}): "
                               f"{_money(o['price'], t['currency'])}")
            bits.append(price_line)
        if t.get("offer") and t["offer"].get("free_delivery"):
            bits.append(f"    Free delivery under the {t['offer']['name']} offer, until "
                        f"{str(t['offer'].get('ends_at'))[:10]}.")
        if t.get("in_stock") is True:
            bits.append("    In stock." if not t.get("made_to_order") else "    Made to order.")
        elif t.get("in_stock") is False:
            bits.append("    OUT OF STOCK in the Hub today.")
        if t.get("payment_methods"):
            bits.append(f"    Payment we accept: {', '.join(t['payment_methods'])}.")
        if t.get("delivery") and not (t.get("offer") or {}).get("free_delivery"):
            bits.append(f"    Delivery: {t['delivery'][:200]}")
        if t.get("post_campaign_not_applied"):
            bits.append(f"    The offer this reel was published with does not apply now "
                        f"({t['post_campaign_not_applied']}) — do not offer it.")
        if t.get("gaps"):
            bits.append("    NOT VERIFIED today: " + "; ".join(t["gaps"])
                        + " — do not state these; ask the customer what you need or hand to a colleague.")
        lines.extend(bits)
    lines.append("Price only from the lines above; a figure seen or heard in the video is history.")
    return "\n".join(lines)


async def context(redis, record: dict, *, owner: str, channel: str, question: str | None = None,
                  db=None) -> str:
    """The full block for a turn: today's terms for every linked variant,
    this customer's confirmed quotes, the one applicable offer."""
    from app.services import campaign_book as cb, messaging as svc, promotions
    from app.services.app_settings import get_value

    async def go(s):
        catalog = await svc.catalog_items(s, redis)
        camps = await cb.load(s, include_ended=True)      # an ended one must say so
        leg = cb.legacy(await promotions.active_campaign(s, redis))
        if leg:
            camps.append(leg)
        business = parse_business_terms(await get_value(s, BUSINESS_TERMS_KEY))
        currency, market = await _customer_money(s, owner, channel)
        terms = []
        for p in record.get("products") or []:
            q = await quote_for(s, owner, p)
            terms.append(current_terms(p, catalog, campaigns=camps, business=business,
                                       currency=currency, market=market, channel=channel,
                                       publication=record.get("publication"), quote=q))
        return terms
    try:
        if db is not None:
            terms = await go(db)
        else:
            from app.database import AsyncSessionLocal
            async with AsyncSessionLocal() as s:
                terms = await go(s)
    except Exception as exc:
        _log.info("record terms unavailable: %s", exc)
        terms = [{"product": p.get("product_name"), "sku": p.get("variant_sku"),
                  "gaps": ["today's terms could not be read"]} for p in record.get("products") or []]
    return note(record, terms, question=question)


async def _customer_money(db, owner: str, channel: str) -> tuple[str, str | None]:
    """The currency and market the customer is quoted in — services/market,
    the ONE place that decides it (USD when nothing places them)."""
    try:
        from app.services.market import customer_market
        cur, loc = await customer_market(db, channel, owner.partition(":")[2])
        return str(cur or "USD").upper(), (loc or {}).get("country_iso")
    except Exception:
        return "USD", None
