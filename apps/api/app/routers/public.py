"""Public, unauthenticated storefront — the customer-facing shareable catalog.

Reads the hub's PUBLIC product data (via the same cached client the agent sells
from) and returns ONLY customer-relevant fields. A shared catalog link therefore
never exposes Neema's internal database, order data, customer records, or the
admin surface — the whole point of a customer-faced view.

Mounted at /api/public with NO auth dependency.
"""
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Request, HTTPException, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hub_client, money
from app.core.config import settings
from app.database import get_db

router = APIRouter()


def _clean_phone(raw: str | None) -> str:
    """Digits only, no leading +/0-cc juggling beyond stripping symbols."""
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    return digits.lstrip("0") if digits.startswith("0") and len(digits) > 9 else digits


def _order_url(name: str | None) -> str | None:
    """A one-tap WhatsApp order link, pre-filled with the product name. Built
    server-side so the number stays out of the client bundle. None if unset."""
    num = (settings.whatsapp_handoff_number or "").lstrip("+").strip()
    if not num:
        return None
    msg = f"Hi Bethany House! I'm interested in {name}." if name else "Hi Bethany House!"
    return f"https://wa.me/{num}?text={quote(msg)}"


def _money(v):
    """The hub's figure, untouched (KES 12,000 · ZMW 1,260 · $130 · $4.50):
    whole when whole, to the cent otherwise — never rounded to a unit. A
    positive amount never shows as 0 (a $0.30 cup, not $0); None for nothing."""
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return money.exact(v, floor_cent=True)


def _resolve_price(prices: dict, ccy: str):
    """(amount, currency) to show a customer whose money is `ccy`, from the hub's
    multi-currency map. Kenya → KES (converting from USD only if KES is missing).
    Everyone else → THEIR currency when the hub prices it (a Zambian sees ZMW),
    otherwise USD — real when the hub has it, else approximated from KES so an
    international viewer is never shown shillings or a $0. This is how one shared
    catalog speaks each customer's money."""
    prices = prices or {}
    ccy = (ccy or "USD").upper()
    rate = settings.usd_kes_rate or 100
    if ccy == "KES" and not prices.get("KES") and prices.get("USD"):
        # Older public cards support deriving the home price when only USD is
        # present. Preserve that compatibility without changing Hub pricing.
        return _money(prices["USD"] * rate), "KES"
    # A page explicitly labelled in another currency may only display an
    # existing Hub price in that currency; otherwise label the USD fallback.
    display = ccy if ccy == "KES" or prices.get(ccy) else "USD"
    return _money(hub_client.catalog_price({"prices": prices}, display, usd_rate=rate)), display


def _variant_card(v: dict, ccy: str, product_name: str = "") -> dict:
    """The variant as a shopper sees it — ONE label everywhere (core/variants):
    the product's name plus what tells the variant apart, "Straight Collar —
    8 inch" (owner, 2026-09-25: six collar sizes at six prices under one
    label said nothing about which was which)."""
    from app.core.variants import variant_label
    label = v.get("label") or variant_label(product_name, v)
    price, cur = _resolve_price(v.get("prices") or {}, ccy)
    return {"label": label, "price": price, "currency": cur}


def _card(p: dict, ccy: str = "USD") -> dict:
    """The customer-safe projection of a catalogue product, priced in the
    viewer's own currency (`ccy`). Varied products carry their size/colour
    options + a price range, all in that currency."""
    prices = p.get("prices") or {}
    price, cur = _resolve_price(prices, ccy)
    card = {
        "slug":          p.get("slug"),
        "name":          p.get("name"),
        "category":      p.get("category"),
        "description":   p.get("description"),
        "price":         price,
        "currency":      cur,
        "image_url":     p.get("image_url"),
        "thumbnail_url": p.get("thumbnail_url"),
        # Producible items are made-to-order — the catalog shows "Made to order"
        # rather than a stock count, so they're never wrongly "out of stock".
        "made_to_order": bool(p.get("is_producible")),
        "in_stock":      bool(p.get("in_stock", True)),
        "order_url":     _order_url(p.get("name")),
    }
    variants = p.get("variants") or []
    if variants:
        # each DISTINCT variant once: five hub rows that read the same and
        # cost the same are one line to a customer
        vcards, seen = [], set()
        for v in variants:
            vc = _variant_card(v, ccy, p.get("name") or "")
            key = (str(vc.get("label") or "").lower(), vc.get("price"))
            if key in seen:
                continue
            seen.add(key)
            vcards.append(vc)
        card["variants"] = vcards
        amts = [vc["price"] for vc in vcards if isinstance(vc["price"], (int, float))]
        if amts and min(amts) != max(amts):
            card["price_from"], card["price_to"] = min(amts), max(amts)
    return card


async def _catalog(request: Request) -> list[dict]:
    redis = getattr(request.app.state, "redis", None)
    try:
        items = await hub_client.fetch_hub_catalog(redis)
        if any(p.get("catalogue_stale") for p in items):
            raise HTTPException(status_code=503, detail="Catalog temporarily unavailable")
        return items
    except Exception:
        raise HTTPException(status_code=503, detail="Catalog temporarily unavailable")


def _ccy_param(request: Request) -> str:
    """The currency to price the catalog in — `?ccy=` (or `?country=` ISO) from
    the link Neema shared, so each customer sees their own money. USD default."""
    from app.core.countries import currency_for_country
    q = request.query_params
    ccy = (q.get("ccy") or "").strip().upper()
    if ccy.isalpha() and len(ccy) == 3:
        return ccy
    country = (q.get("country") or q.get("c") or "").strip()
    if country:
        return currency_for_country(country)
    return "USD"


@router.get("/catalog")
async def public_catalog(request: Request):
    """Every sellable product as a customer card, priced in the viewer's currency."""
    items = await _catalog(request)
    ccy = _ccy_param(request)
    return [_card(p, ccy) for p in items if p.get("name") and p.get("slug")]


@router.get("/catalog/{slug}")
async def public_product(slug: str, request: Request):
    """One product's detail — includes the full image gallery."""
    items = await _catalog(request)
    p = next((x for x in items if x.get("slug") == slug), None)
    if not p:
        raise HTTPException(status_code=404, detail="Product not found")
    card = _card(p, _ccy_param(request))
    card["images"] = p.get("images") or []
    return card


@router.post("/order/measure")
async def submit_measurement(
    body: dict,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """A customer's free-form made-to-order request (measurements + notes) for a
    catalogue item. This is an ENQUIRY, not a hub order: it lands flagged in the
    staff inbox (as an inbound message on the customer's phone-keyed conversation,
    switched to human mode) so a colleague reviews it and sets up production. No
    anonymous web form ever writes a real order/payment to the hub."""
    slug = (body.get("slug") or "").strip()
    name = (body.get("name") or "").strip()
    phone = _clean_phone(body.get("phone"))
    if not name or len(phone) < 9:
        raise HTTPException(status_code=422, detail="Please provide your name and a valid phone number.")

    items = await _catalog(request)
    prod = next((x for x in items if x.get("slug") == slug), None)
    prod_name = (prod or {}).get("name") or (body.get("product") or "a made-to-order item")

    # Rate-limit: one submission per (phone, product) per 5 min — stops accidental
    # double-taps and casual spam without blocking a genuine second request.
    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        try:
            ok = await redis.set(f"measure:{phone}:{slug or 'x'}", "1", nx=True, ex=300)
            if not ok:
                return {"ok": True, "message": "We've already received your request — we'll be in touch shortly!"}
        except HTTPException:
            raise
        except Exception:
            pass

    # Compose the enquiry text from whatever free-form fields were sent.
    measurements = body.get("measurements") or {}
    notes = (body.get("notes") or "").strip()
    location = (body.get("location") or "").strip()
    lines = [f"🧵 Made-to-order request — {prod_name}", f"From: {name} ({phone})"]
    if isinstance(measurements, dict):
        for k, v in measurements.items():
            if str(v).strip():
                lines.append(f"• {k}: {str(v).strip()}")
    elif str(measurements).strip():
        lines.append(f"• Measurements: {str(measurements).strip()}")
    if location:
        lines.append(f"• Delivery: {location}")
    if notes:
        lines.append(f"Notes: {notes}")
    text = "\n".join(lines)

    from app.services.messaging import provision_user
    from app.services.channel import get_or_create_conversation
    from app.models.message import Message, MsgDirection, MsgSender
    from app.models.conversation import InterceptMode
    from app.models.intercept import Intercept, InterceptAction
    from app.models.production_enquiry import ProductionEnquiry

    user = await provision_user(db, phone, name=name, name_source="web_form")
    conv = await get_or_create_conversation(db, "whatsapp", phone, person_id=user.person_id)
    conv.intercept_mode = InterceptMode.human          # hand to a human, don't auto-sell
    conv.last_message_at = datetime.now(timezone.utc)
    conv.last_message_preview = f"🧵 Made-to-order: {prod_name}"[:100]
    db.add(Message(
        channel="whatsapp", external_id=phone, wa_id=phone,
        person_id=user.person_id, conversation_id=conv.id,
        direction=MsgDirection.inbound, sender=MsgSender.user, text=text,
    ))
    db.add(Intercept(
        conversation_id=conv.id, action=InterceptAction.flag,
        note=f"Made-to-order measurement request — {prod_name}",
    ))
    # Structured record so a colleague can push it to the hub in one tap.
    enq = ProductionEnquiry(
        product_slug=slug or None,
        product_name=prod_name,
        hub_product_id=(prod or {}).get("hub_product_id"),
        customer_name=name,
        phone=phone,
        country_iso=(getattr(user, "country_iso", None) or None),
        measurements=(measurements if isinstance(measurements, dict) else {"notes": str(measurements)}),
        notes=notes or None,
        location=location or None,
        conversation_id=conv.id,
        person_id=user.person_id,
        status="new",
    )
    db.add(enq)
    await db.commit()

    # Put the figures on the customer's file too, so Neema recalls them on ANY
    # channel next time ("same measurements as last time?") instead of making a
    # returning customer be measured all over again. Best-effort.
    if isinstance(measurements, dict) and measurements:
        try:
            from app.agent import measurements as mm
            await mm.save_measurements(db, user.wa_id, measurements,
                                       channel="whatsapp", source="website form")
        except Exception:
            pass

    if redis is not None:
        try:
            import json
            await redis.publish(f"ws:channel:{conv.id}", json.dumps({
                "type": "new_message", "conversationId": str(conv.id),
                "channel": "whatsapp", "sender": "user", "text": text,
            }))
        except Exception:
            pass

    return {"ok": True, "reference": str(enq.id),
            "message": "Thank you! We've received your measurements and will confirm your made-to-order shortly."}


# ── Customer order tracking ───────────────────────────────────────────────────
# The enquiry's UUID is an unguessable capability token (given to the customer on
# submit), so tracking needs no login and orders can't be enumerated. Returns
# ONLY a coarse stage + product name — never phone, prices, or internal ids.

_TRACK_STAGES = ["received", "in_production", "ready", "delivered"]


@router.get("/order/track/{ref}")
async def track_order(ref: str, request: Request, db: AsyncSession = Depends(get_db)):
    from app.models.production_enquiry import ProductionEnquiry
    import uuid as _uuid
    try:
        eid = _uuid.UUID(ref)
    except (ValueError, TypeError):
        raise HTTPException(status_code=404, detail="Order not found")
    e = await db.get(ProductionEnquiry, eid)
    if not e:
        raise HTTPException(status_code=404, detail="Order not found")

    stage = "received"
    if e.status == "declined":
        stage = "closed"
    elif e.status == "pushed":
        stage = "in_production"
        if e.hub_order_id:
            try:
                redis = getattr(request.app.state, "redis", None)
                st = await hub_client.fetch_order_status(e.hub_order_id, redis) or {}
                fulfil = (st.get("fulfillment_status") or "").lower()
                sraw = (st.get("status") or "").lower()
                if fulfil in ("delivered", "fulfilled") or sraw in ("delivered", "completed"):
                    stage = "delivered"
                elif fulfil in ("ready", "ready_for_pickup", "packed", "picked"):
                    stage = "ready"
            except Exception:
                pass  # keep "in_production" on any hub hiccup

    return {
        "product_name": e.product_name,
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "order_number": e.hub_order_number,
        "stage": stage,                         # received | in_production | ready | delivered | closed
        "stages": _TRACK_STAGES,
    }
