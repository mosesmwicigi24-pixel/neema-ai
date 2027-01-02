"""Tier 2 agent tools — the actions Neema can take.

Each tool wraps capability we already built for the hub integration, exposed to
the model as a callable. The model decides WHEN to call them; these functions
own the how (server-authoritative pricing, stock, order creation).
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import hub_client, money
from app.core.config import settings
from app.routers.order_link import assign_short_ref
from app.core.countries import resolve_country
from app.core.synonyms import canonical as _canonical, range_for as _range_for, range_members as _range_members
from app.core import vernacular as _vernacular
from app.models.order_event import OrderEvent
from app.models.user import User
from app.services import messaging as svc
from app.services.market import users_for_person
from app.services.state_lock import lock_for_write
from app.agent import cart as cartmod
from app.services import checkout as _checkout
from app.agent import order_sheet
from app.agent import memory as memorymod

_log = logging.getLogger("neema.agent")


@dataclass
class ToolContext:
    db: AsyncSession
    redis: object
    wa_id: str
    currency: str = "KES"   # display currency for THIS customer (KES | USD | ZMW)
    usd_rate: int = 100     # KES per 1 USD (config.usd_kes_rate)
    channel: str = "whatsapp"  # source channel (whatsapp | messenger | instagram)
    # Catalogue rows the agent actually looked at this turn, in order — full hub
    # dicts (so they carry `slug`, which the model's own view deliberately omits).
    # Lets a caller link to the EXACT product the agent priced instead of
    # re-guessing it from the reply text. Survives dataclasses.replace().
    seen_products: list = field(default_factory=list)
    # hub ids of rows that matched only SOME of the customer's words (audit C11)
    partial_products: set = field(default_factory=set)
    # Draft/preview mode: look-only. Tools must not write ANYTHING — not even a
    # best-effort side log like a demand signal.
    read_only: bool = False
    # The only tools this turn may RUN (None = every tool it was shown). A
    # copilot draft and its scribe pass are shown one shared list so they read
    # one cache entry; what each may actually do is decided here, at the call.
    allowed_tools: frozenset | None = None
    # The server PLACED this customer (a WhatsApp number's prefix, an IP-located
    # web visitor, a social identity's evidence chain): their market currency is
    # decided, and a search_catalog `currency` argument cannot move it. Live
    # misses (2026-10-29): South African numbers searched in ZMW ("ZMW 2,600",
    # then "it's in US dollars — $130" to the same man), Tanzanian numbers in
    # KES because they wrote Swahili. Only their own words move a placed
    # customer — capture_contact naming a town in a hub-priced market.
    market_locked: bool = False
    # Set rows whose CONTENTS this customer has already been told
    # (fingerprinted `set:` keys, agent/said_once): the row then says "the set", not the list.
    said: frozenset = field(default_factory=frozenset)
    # Keep the already-loaded catalogue reference for delivered-reply set memory.
    # This is never projected into the model prompt.
    said_once_catalog: list = field(default_factory=list)
    # Cart lines ADDED in this very turn (their names): undoing one's own
    # addition needs no customer quote (agent/order_sheet).
    cart_touched: list = field(default_factory=list)
    # The message being answered — one of the places a removal's quote may be
    # found (the stored record is the other).
    customer_words: tuple = ()
    catalog_quantity_context: tuple = ()
    comparison_pending: bool = False
    # PHOTOS AND CARDS GO OUT WITH A REPLY THAT PASSED (audit H2). A live turn
    # sets this to a list: a tool that would send media queues the send here
    # and the turn delivers it once the reply has cleared the gate and the
    # policy step — or withholds it with a held reply. None (a direct call, a
    # test, an older caller) sends at once, as before.
    outbox: list | None = None
    public_comment: bool = False
    inbound_ids: tuple = ()
    # Candidate-only exact variant lookup/model projection. Disabled callers
    # continue to use the established catalogue matcher and full result.
    compact_catalog: bool = False
    # Server-classified private single-item enquiry. The writer cannot narrow
    # away a requested material, configuration or component through tool args.
    enquiry_subject: str | None = None
    enquiry_unresolved: bool = False
    enquiry_ambiguous: bool = False
    availability_checks: dict = field(default_factory=dict)


def _channel_label(ctx: "ToolContext") -> str:
    """The honest channel for records: a web-chat session runs through the
    WhatsApp code path but is NOT WhatsApp — label its data 'web'."""
    return "web" if str(ctx.wa_id or "").startswith("web_") else ctx.channel


def _kes_rate_for(ctx: "ToolContext", ccy: str):
    """KES per 1 unit of a display currency — the conversion fallback when the
    hub carries no explicit price row in that currency."""
    # the hub's own rate, read from its product prices, before the number in
    # settings (owner, 2026-11-16: the hub is the one source of truth)
    from app.services import fx as _fx
    if ccy == "USD":
        return ctx.usd_rate or 100
    return _fx.hub_per(ccy, (settings.zmw_kes_rate or 5) if ccy == "ZMW" else None)


def _display(kes, ctx: "ToolContext"):
    """Convert a KES amount to the customer's display currency — the fallback
    for when the hub carries no price row in it. Catalogue/cart amounts are
    stored in KES; Kenyan customers see KES, everyone else sees KES / their
    currency's rate (USD ÷100, ZMW ÷5), to the cent and exactly as the
    arithmetic gives it: KES 1,250 is $12.50, not $13 (owner rule: no
    rounding). A positive amount never collapses to 0 — whole-dollar rounding
    once floored a real KES price to '$0' and the agent told a customer cups
    were free."""
    if kes is None:
        return None
    rate = _kes_rate_for(ctx, ctx.currency)
    if rate:
        try:
            v = float(kes) / rate
        except (TypeError, ValueError):
            return kes
        if v <= 0:
            return 0
        return money.exact(v, floor_cent=True)
    return kes


def _to_display(kes, ctx: "ToolContext", price_usd=None, prices=None):
    """Display price for THIS customer, preferring the hub's OWN price in their
    currency (the per-currency `prices` map — USD, ZMW, …), then the legacy
    `price_usd` field for USD, then KES / rate — so a missing/zero currency row
    never surfaces as 0. Kenya → raw KES. Catalogue and cart both go through
    this so quotes and totals stay consistent."""
    return hub_client.catalog_price({"price_kes": kes, "price_usd": price_usd,
                                     "prices": prices or {}}, ctx.currency,
                                    usd_rate=getattr(ctx, "usd_rate", None))


def _fmt_price(v, currency: str) -> str:
    """Human price string for a card body — the hub's figure, untouched:
    'KES 4,000', '$40', '$4.50', '$0.50'. Never rounded to a whole unit."""
    if v is None:
        return ""
    return money.fmt(v, currency) or str(v)


# ── Tool schemas (Anthropic format) ──────────────────────────────────────────

TOOLS: list[dict] = [
    {
        "name": "search_catalog",
        "description": "Search the live Bethany House catalogue for products by name, "
                       "category or keyword. Use this before quoting any price — "
                       "never invent products, prices or availability. Some products "
                       "return a `variants` list (size/colour, each with its OWN price): "
                       "quote the variant the customer picks, or give the `price_range` "
                       "and ask which one — never a single flat price for a varied item.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What the customer is looking for, e.g. 'cassock', 'communion cups', 'anointing oil'"},
                "currency": {"type": "string", "enum": ["KES", "USD", "ZMW"],
                             "description": "Override the display currency the moment evidence places a customer we could NOT place: 'KES' when they say they are in Kenya, name a Kenyan town or church, write in Swahili, or ask for shillings (our home prices); 'ZMW' when they say they are in Zambia (our own Kwacha prices). Leave unset otherwise — one currency at a time, never two. Ignored when their number or record already sets their currency."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "apply_offer",
        "description": "Play the running discount for THIS customer, and get the exact "
                       "figures to quote. Call it ONLY at the moment the discount can "
                       "close the sale — they asked for a discount, they said it's too "
                       "expensive, or you are landing a big or repeat order. NEVER call it "
                       "on a first quote, never because someone is merely quiet, and never "
                       "just because an offer exists: most customers buy at the list price "
                       "and never ask. Returns the offer's name, percentage, the list price "
                       "and the offer price for the NAMED item, and records that this "
                       "customer was given it so the order is billed at what you said.",
        "input_schema": {
            "type": "object",
            "properties": {
                "product": {"type": "string",
                            "description": "The item you are discounting, by the hub's name (or the variant's label), as returned by search_catalog. Leave out to read the offer's terms only — nothing is promised without a product."},
            },
        },
    },
    {
        "name": "get_cart",
        "description": "Return the customer's current cart (items, quantities, who each piece is "
                       "for, line and total price, and any item awaiting a colleague's price).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "update_cart",
        "description": "Add, set the quantity of, remove, or clear an item in the cart. "
                       "The product must exist in the catalogue (call search_catalog if unsure). "
                       "`add` = put a NEW item in the cart; an `add` of an item already "
                       "in it changes nothing. `set` = the quantity the customer wants IN "
                       "TOTAL — use it to change the number of an item already in the cart. "
                       "When pieces are for different people, colours or photos, pass "
                       "`details`: one entry PER PIECE. `hold` = an item the customer wants "
                       "that has NO catalogue price (a design 'as in the picture', a colour "
                       "or set we do not list): it is kept on the order as awaiting a "
                       "colleague's price and a colleague is asked — NEVER put a different "
                       "catalogue product in its place. `remove`, `clear`, and a `set` that "
                       "LOWERS a quantity need `customer_said`: the customer's own words "
                       "asking for it, quoted exactly; without them the cart is not changed.",
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "set", "remove", "clear", "hold"]},
                "details": {"type": "array", "description": "One entry per piece on this line.",
                            "items": {"type": "object", "properties": {
                                "for": {"type": "string", "description": "who this piece is for, in the customer's words (e.g. 'himself', 'his spiritual father')"},
                                "colour": {"type": "string"},
                                "photo": {"type": "string", "description": "the photo it was chosen from, e.g. 'photo 2'"},
                                "as_pictured": {"type": "boolean", "description": "true when they asked for it exactly as in that photo"},
                                "note": {"type": "string", "description": "anything else said about this piece (stole, cross, trim, size)"},
                                "status": {"type": "string", "enum": ["confirmed", "tentative"],
                                           "description": "confirmed = the customer said yes to this piece; tentative = raised, not yet confirmed"}}}},
                "description": {"type": "string", "description": "hold only: the item in the customer's words"},
                "customer_said": {"type": "string", "description": "remove / clear / a lower quantity: the customer's exact words asking for it"},
                "product": {"type": "string", "description": "Product name or SKU (ignored for clear). "
                            "For a product with variants, pass the chosen variant's SKU (e.g. "
                            "the SKU returned by search_catalog) so the cart is priced for that exact size/colour."},
                "quantity": {"type": "integer", "description": "Quantity for add/set (default 1)"},
            },
            "required": ["action"],
        },
    },
    {
        "name": "create_order",
        "description": "Place the current cart as an order in the hub. Call ONLY after the "
                       "customer has explicitly confirmed they want to order. Pass `notes` — "
                       "everything the workshop and the delivery team must know from this "
                       "conversation. Returns the order number, the total as quoted in the "
                       "customer's currency, and the ONE secure order link to give them (it "
                       "shows the order, the amount and the payment options). If it returns "
                       "an error, the order was NOT placed: never say it is placed or being "
                       "placed, never give an order number — say a colleague has their order "
                       "and will confirm it with them here. Pass `delivery` with what the "
                       "customer CONFIRMED about where it goes. If it returns `total_changed`, "
                       "the order's total is not what they accepted: no link is given until "
                       "they confirm the revised total (then call create_order again).",
        "input_schema": {"type": "object", "properties": {
            "delivery": {
                "type": "object",
                "description": "Where the order goes, exactly as the customer confirmed it. The "
                               "recipient is whoever RECEIVES the parcel: fill recipient_name / "
                               "recipient_phone only when the customer named them (themselves or "
                               "someone else) — never copy the buyer in by assumption.",
                "properties": {
                    "method": {"type": "string", "enum": ["delivery", "pickup"]},
                    "recipient_name": {"type": "string"},
                    "recipient_phone": {"type": "string"},
                    "address": {"type": "string", "description": "street / estate / area / landmark"},
                    "town": {"type": "string"},
                    "country": {"type": "string"},
                }},
            "notes": {"type": "string",
                      "description": "One line per fact, from the chat: colour / design / fabric per "
                                     "item, sizes or measurements they gave, the deadline or event "
                                     "date, delivery or pickup, the delivery town and area, the "
                                     "recipient if the parcel goes to someone else, anything asked "
                                     "for specially. Measurements already on file are attached "
                                     "automatically."}}},
    },
    {
        "name": "check_order_status",
        "description": "Look up live payment and fulfilment for the order number the "
                       "customer supplied, or their latest order when they give no number. "
                       "Call it to answer 'where's my order?', "
                       "to VERIFY any payment claim in the SAME turn the customer says "
                       "they've paid — never confirm payment without it — and before "
                       "answering any complaint about an order.",
        "input_schema": {"type": "object", "properties": {
            "order_number": {"type": "string", "description": "The full order number supplied by the customer."},
            "payment_report_quotes": {"type": "array", "items": {"type": "string"},
                "description": "Only when the customer explicitly says a payment for their purchase "
                               "has already been made, quote the exact original-language clause(s) "
                               "from the current incoming message(s). Never translate or quote "
                               "history, a question, future promise, failed, reversed or refunded payment, "
                               "an unrelated transfer, or a receipt/amount alone. Omit otherwise."},
        }},
    },
    {
        "name": "capture_customer",
        "description": "Save details the customer shares — their name, delivery location, "
                       "role/title (Bishop, Rev, Pastor, Founder…) and church/ministry/"
                       "organization — so orders are correct and the team knows who they "
                       "serve. Capture what comes up naturally; never interrogate.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "location": {"type": "string"},
                "role": {"type": "string", "description": "Their title/role, e.g. Bishop, Pastor, Founder & CEO"},
                "organization": {"type": "string", "description": "Their church/ministry/organization name"},
            },
        },
    },
    {
        "name": "add_tags",
        "description": "Tag this customer with short attributes you learn from the chat — "
                       "interests or the products they care about (e.g. 'vestments', "
                       "'communion supplies', 'wholesale', 'clergy'). Helps segment leads. "
                       "1-3 word tags; don't tag their country (that's automatic).",
        "input_schema": {
            "type": "object",
            "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
            "required": ["tags"],
        },
    },
    {
        "name": "set_lead_source",
        "description": "Record where this customer first heard about us, when it comes up "
                       "naturally (don't interrogate). Use one of: facebook, instagram, tiktok, "
                       "youtube, whatsapp, referral, walk_in, website, google, other.",
        "input_schema": {
            "type": "object",
            "properties": {"source": {"type": "string"}},
            "required": ["source"],
        },
    },
    {
        "name": "remember",
        "description": "Save a durable fact about this customer (a preference, their church, "
                       "size, etc.) so you recall it in future chats. Use sparingly for "
                       "genuinely useful, lasting facts.",
        "input_schema": {
            "type": "object",
            "properties": {"fact": {"type": "string"}},
            "required": ["fact"],
        },
    },
    {
        "name": "handoff_to_human",
        "description": "Escalate to a human agent when the customer explicitly asks for a "
                       "person, or needs a human-only decision OUTSIDE any complaint (a "
                       "discount, a bespoke commission). A REFUND request, a COMPLAINT, or "
                       "any dissatisfaction goes through raise_complaint instead — that "
                       "keeps you in the conversation while the team is brought in, so the "
                       "customer is never left waiting in silence.",
        "input_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
    {
        "name": "raise_complaint",
        "description": "Put a complaint in front of the team as a COMPLETE CASE, after you "
                       "have acknowledged it and looked into it. Use this for any "
                       "dissatisfaction — a late or missing order, a wrong or damaged item, "
                       "being charged incorrectly, nobody replying, or a customer telling us "
                       "something is wrong. Call it ONLY after you have checked what you can "
                       "(check_order_status, the catalogue) so the team inherits your "
                       "findings, not just 'customer is upset'. A colleague always follows up "
                       "and has the final word — but you STAY in the conversation and keep "
                       "answering factual questions until they do. Never promise a refund, a "
                       "discount, a replacement or a specific resolution: say a colleague is "
                       "picking it up and, when you can, by when.",
        "input_schema": {
            "type": "object",
            "properties": {
                "issue": {"type": "string",
                          "description": "what the customer says went wrong, in their terms"},
                "findings": {"type": "string",
                             "description": "what YOU checked and found (order status, dates, "
                                            "the catalogue) — the facts the colleague needs"},
                "wanted": {"type": "string",
                           "description": "what the customer is asking for (refund, replacement, "
                                          "delivery, an explanation) — say 'unclear' if unstated"},
                "severity": {"type": "string", "enum": ["low", "normal", "high"],
                             "description": "high = money lost, an event/date at risk, or public anger"},
            },
            "required": ["issue"],
        },
    },
    {
        "name": "check_availability",
        "description": "Ask the team to confirm whether we can supply an item you cannot "
                       "confirm yourself (not in the catalogue, or an unusual variant). Use "
                       "this INSTEAD of telling the customer we don't have something — we "
                       "never say that. It alerts the team without ending your conversation, "
                       "so you keep serving them in the same breath. Pass the item in the "
                       "customer's own words.",
        "input_schema": {
            "type": "object",
            "properties": {"item": {"type": "string",
                                    "description": "The item to confirm, in the customer's words"}},
            "required": ["item"],
        },
    },
    {
        "name": "whatsapp_checkout_link",
        "description": "LAST RESORT ONLY — a one-tap WhatsApp link for a customer you cannot "
                       "serve where they already are. Buying intent is NOT a reason to call "
                       "this: 'I'll take it' / 'how do I pay' means CLOSE THE SALE HERE "
                       "(capture_contact for their number, then create_order). Call this ONLY "
                       "when they decline to share a phone number, they ask to move to "
                       "WhatsApp themselves, or the order genuinely cannot be placed in this "
                       "chat. Never use it to move a willing buyer — sending a ready customer "
                       "away loses the sale. Pass a SHORT product summary (a few words, never "
                       "the full order breakdown); share the returned tiny link exactly as given.",
        "input_schema": {
            "type": "object",
            "properties": {"product": {"type": "string",
                                       "description": "SHORT product summary to pre-fill, max ~8 words, "
                                                      "e.g. 'white cassock full set'"}},
            "required": [],
        },
    },
    {
        "name": "capture_contact",
        "description": "Save details the customer explicitly shares about themselves on any channel. "
                       "Call this in the same turn when they give a name, phone, email, city, location, "
                       "or delivery address, even if only one detail is known. Keep their current "
                       "location separate from the parcel destination. NEVER re-ask a name you can see "
                       "in the profile or conversation. Save only volunteered details from public comments. A forwarded "
                       "contact card can describe someone else. A shared WhatsApp number stays "
                       "unverified until the customer uses the WhatsApp handoff or staff verify the link.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "the customer's name"},
                "phone": {"type": "string", "description": "phone/WhatsApp number if they shared it"},
                "location": {"type": "string", "description": "where the buyer says they are, not the parcel destination"},
                "city": {"type": "string", "description": "the town or city the customer says they are in"},
                "email": {"type": "string", "description": "their own explicitly shared email address"},
                "delivery_location": {"type": "string", "description": "the full delivery destination in the customer's words"},
                "address_line1": {"type": "string", "description": "street address they gave for delivery, including the building or house number"},
                "address_line2": {"type": "string", "description": "additional delivery address details such as apartment, suite, or floor"},
                "region": {"type": "string", "description": "state, province, or county they gave for the delivery address"},
                "postal_code": {"type": "string", "description": "postal code they gave for the delivery address"},
                "role": {"type": "string", "description": "their title/role if mentioned, e.g. Bishop, Pastor, Founder"},
                "organization": {"type": "string", "description": "their church/ministry/organization if mentioned"},
            },
            "required": [],
        },
    },
    {
        "name": "pause_conversation",
        "description": "Pause this conversation for 2 hours — a buying signal from them (an item, "
                       "a price, the order, a photo) lifts it at once, so a buyer is never locked "
                       "out. Two uses: (1) after ~3 consecutive "
                       "customer turns that stay outside Bethany House business (legal advice, "
                       "ministry counselling, off-topic chat) despite gentle redirection — send "
                       "one brief kind closing line, then call this; (2) to END a repeated "
                       "gift/hardship appeal AFTER your one brief closing line (see GIFT "
                       "REQUESTS AND HARDSHIP APPEALS); (3) when your context carries a PACING "
                       "note and they are only chatting — after your one warm close that says "
                       "how to resume. Never use it on a buying customer, a complaint, or an "
                       "open order.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "share_catalog",
        "description": "Share a link to our online catalog so the customer can SEE product "
                       "photos, prices and details and order in one tap. Use when they ask to "
                       "see products, ask 'do you have photos', want to browse, or you're "
                       "describing an item that has a picture. Pass the product name to link "
                       "straight to that item; omit it to share the whole catalog.",
        "input_schema": {
            "type": "object",
            "properties": {"product": {"type": "string",
                                       "description": "a specific product to link to, e.g. 'black cassock'; omit for the full catalog"}},
            "required": [],
        },
    },
    {
        "name": "save_parish",
        "description": "Record which CHURCH/PARISH this customer belongs to, the moment "
                       "they mention it ('I'm from St Mary's Nakuru', 'our cathedral needs "
                       "…', 'kanisa letu…'). The parish is the real buyer behind many "
                       "individual contacts — recording it groups the priest, the secretary "
                       "and the choir master into one institutional customer. Pass the "
                       "church name as they said it, and the town if mentioned.",
        "input_schema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "the church/parish name, e.g. \"St Mary's Nakuru\""},
                "location": {"type": "string", "description": "town/area if they mentioned it"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "church_calendar",
        "description": "The Church season right now, the vestment COLOUR it calls for, "
                       "and which seasons are coming up soon. Use it whenever colour or "
                       "timing matters — 'what colour for Advent?', 'will it be ready for "
                       "Easter?', or when a customer is choosing a vestment and the next "
                       "season is near. Never guess a season's date or colour: the dates "
                       "move every year (Easter is a moveable feast) — call this.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "save_measurements",
        "description": "Save the customer's body measurements so we NEVER ask for them "
                       "again. Call this the moment they give you any figure — chest, "
                       "length, sleeve, waist, shoulder, height, head size, collar, "
                       "shoe — even one at a time, and even mid-sentence. Pass what "
                       "they said, with units as they said them (e.g. chest '42in', "
                       "height '5ft10'). Merges with what's already on file, so "
                       "sending one corrected figure never wipes the rest. Several "
                       "wearers (a choir, a team of deacons): prefix each label with "
                       "the wearer, e.g. {\"Deacon 1 chest\": \"40in\", \"Deacon 2 "
                       "chest\": \"44in\"} — one list per person, never averaged.",
        "input_schema": {
            "type": "object",
            "properties": {
                "measurements": {
                    "type": "object",
                    "description": "Label → value, e.g. {\"chest\": \"42in\", \"length\": \"58in\"}",
                    "additionalProperties": {"type": "string"},
                },
            },
            "required": ["measurements"],
        },
    },
    {
        "name": "send_product_cards",
        "description": "Show the customer PRODUCT CARDS — each with the product photo, name, "
                       "price and a 'View' button that opens the product page. This is the "
                       "visual way to present products on WhatsApp (like a mini shop): use it "
                       "instead of typing product names/prices/links as text whenever you show "
                       "catalogue items, alternatives, or what's in their cart. Call "
                       "search_catalog first, then pass the EXACT product names (or SKUs) to "
                       "display. When you show ONE product and our catalogue holds several "
                       "photos of it, up to four of them (the main photo and the next three "
                       "angles, in the shop's own order) are sent automatically as an album — "
                       "so for 'send me pictures of X' just call this with X "
                       "alone; never say more photos aren't possible. After the cards are sent, "
                       "add only a short line (e.g. ask which one, or their size) — never "
                       "re-list the names, prices or links in text. Once an item is on the "
                       "customer's order, the same item in ANOTHER finish or colour is not sent "
                       "on your own judgement: it needs `customer_asked`. For a GENERAL "
                       "question about one kind of thing, with no single item named yet "
                       "('do you have trays?', 'show me your chalices'), pass `all_of` "
                       "instead of `products`: one card goes out for EVERY product of that "
                       "kind, each with its main photo, cheapest first.",
        "input_schema": {
            "type": "object",
            "properties": {
                "products": {"type": "array", "items": {"type": "string"},
                             "description": "Exact product names or SKUs to show as cards, in order (max 6)."},
                "all_of": {"type": "string",
                           "description": "For a general question about one KIND of product: the kind, in "
                                          "the shop's own word ('tray', 'communion trays', 'chalice'). "
                                          "Every product of that kind is shown, main photo each. Use it "
                                          "instead of `products`."},
                "customer_asked": {"type": "string",
                                   "description": "Only when the item they chose is on their order and "
                                                  "you are showing the same item in another finish or "
                                                  "colour: the customer's EXACT words asking to see or "
                                                  "compare it."},
            },
            "required": [],
        },
    },
    {
        "name": "schedule_check_in",
        "description": "Book a future check-in the customer agreed to — the moment they "
                       "name a time ('in two weeks', 'end month', 'after Sunday', "
                       "'next month'). TWO cases, both count: (a) when they'll next "
                       "need supplies (divai, wafers, cups…), and (b) when they've said "
                       "they'll GET BACK TO US on a purchase they're still deciding — "
                       "a reminder about that order, or when to have the delivery "
                       "ready. The system messages them then, automatically. Call it IN "
                       "THE SAME TURN they name the time; then tell them plainly you'll "
                       "check in then. A named time is a promise we keep, never a "
                       "pleasantry. For a NAMED DAY ('Sunday', 'next Tuesday', "
                       "'tomorrow') pass it as on_day and let the system do the "
                       "calendar maths — never count the days yourself. ONE open "
                       "check-in per customer per purpose: calling it again for the "
                       "same purpose MOVES the date instead of booking a second one, and "
                       "the result says when it was already booked — then confirm that "
                       "day to them rather than promising it afresh.",
        "input_schema": {
            "type": "object",
            "properties": {
                "about": {"type": "string",
                          "enum": ["purchase_decision", "supplies", "delivery"],
                          "description": "What the check-in is about: 'purchase_decision' "
                                         "(they are still deciding on a purchase and named "
                                         "when to come back), 'supplies' (when their divai, "
                                         "wafers, cups… will need replenishing), 'delivery' "
                                         "(the date they need an order ready by)."},
                "on_day": {"type": "string",
                           "description": "The day they named: monday…sunday, "
                                          "'tomorrow', or 'next week'. Preferred "
                                          "over days_from_now whenever they named "
                                          "a day rather than a number."},
                "days_from_now": {"type": "integer",
                                  "description": "When to check in, in days (e.g. 'two weeks' = 14, 'end month' = 30)."},
                "reason": {"type": "string",
                           "description": "What to check on, in plain words — e.g. \"they expect their divai and communion cups to run out around then; offer the next delivery\"."},
            },
            "required": ["days_from_now", "reason"],
        },
    },
    {
        "name": "prepare_quotation",
        "description": "Prepare a formal written quotation from the current cart — for a "
                       "parish, committee or organisation that needs it in writing before "
                       "approving the purchase. Build the cart with update_cart first. "
                       "Returns the quotation text: send it as your message exactly as "
                       "returned (you may add ONE warm line before it) — never retype or "
                       "alter the figures.",
        "input_schema": {
            "type": "object",
            "properties": {
                "addressed_to": {
                    "type": "string",
                    "description": "Who it is for — e.g. \"St Mary's Parish, Nakuru\" or the customer's name."},
            },
            "required": [],
        },
    },
]

# Registered only when a guide image is configured: the tool list must be
# byte-stable per deploy (it heads the prompt-cache prefix), and settings are
# fixed at boot — so this is a deploy-time constant, not a per-turn branch.
if settings.measurement_guide_url:
    TOOLS.append({
        "name": "send_measurement_guide",
        "description": "Send our labelled how-to-measure diagram to this customer. Use it "
                       "the FIRST time you ask for measurements (chest, length, sleeve…) so "
                       "they can see exactly how to take each one — then ask for the figures "
                       "in your own short line. Never re-send it in the same conversation.",
        "input_schema": {"type": "object", "properties": {}, "required": []},
    })


# ── Dispatch ─────────────────────────────────────────────────────────────────

async def run_tool(name: str, args: dict, ctx: ToolContext) -> dict:
    try:
        fn = _HANDLERS.get(name)
        if fn is None:
            return {"error": f"unknown tool {name}"}
        if ctx.allowed_tools is not None and name not in ctx.allowed_tools:
            return {"error": f"{name} is not available on this turn — only "
                             f"{', '.join(sorted(ctx.allowed_tools))} run here"}
        return await fn(args or {}, ctx)
    except Exception as exc:  # tools never crash the loop — the model sees the error
        _log.warning("tool %s failed for %s: %s", name, ctx.wa_id, exc)
        return {"error": str(exc)[:300]}


# The little words a product name never turns on. A caption or a comment
# carries them by the dozen ("we have … at … our … from … this"); matching
# them is how a random hub row became "the item they asked about".
_SEARCH_STOP = frozenset({
    "the", "and", "for", "with", "our", "your", "you", "this", "that", "these",
    "those", "from", "have", "has", "are", "was", "were", "new", "now", "today",
    "order", "make", "call", "calling", "bethany", "house", "shop", "available",
    "restocked", "restock", "stay", "tuned", "client", "design", "designs",
    "finished", "work", "show", "going", "gave", "share", "more", "please",
    "kindly", "all", "any", "one", "how", "much", "what", "where", "when",
    "which", "who", "why", "can", "get", "buy", "need", "want", "like", "just",
    "here", "there", "only", "also", "very", "south", "africa", "kenya",
    "nairobi", "world", "worldwide", "ship", "shipping", "delivery", "deliver",
    "price", "prices", "cost", "bei", "gani", "ngapi", "pesa", "na", "ya", "wa",
    "za", "kwa", "sasa", "leo", "is", "it", "its", "of", "in", "on", "to", "at",
    "an", "a", "we", "us", "do", "does", "did", "be", "by", "or", "if", "so",
    # The same little words in the languages customers write and SPEAK to us
    # (voice note → sale, 2026-10-05): "nataka kasoki", "hicho kisinia cha
    # kubebea vikombe pamoja na…", "je cherche une chemise pour…", "quiero
    # la bandeja para…" — the filler made an all-word match impossible, so a
    # clear ask fell to the any-word fallback or to nothing.
    "nataka", "ninataka", "nahitaji", "naitaji", "ninahitaji", "naomba",
    "ningependa", "natafuta", "nipe", "tafadhali", "habari", "shalom", "cha",
    "vya", "yake", "yangu", "yetu", "hii", "hiyo", "hizi", "hizo", "ile",
    "hicho", "kile", "vile", "kama", "pamoja", "bila", "peke", "sana", "moja",
    "des", "les", "pour", "une", "avec", "mon", "mes", "cherche", "voudrais",
    "veux", "besoin", "combien", "prix", "para", "con", "com", "una", "uno",
    "uma", "los", "las", "del", "quiero", "precio", "preco", "quanto",
    "cuanto", "necesito", "preciso", "pastorale", "pastorales", "several", "couple", "dozen",
    "hundred", "thousand",
    # The labels of a voice-note turn ("🎤 (voice note): …", "(machine
    # translation — where it differs, their own words above rule: …)"): the
    # gate's own search for "what they asked" (runtime._ask_query) read every
    # voice turn as "voice note communion tray…" and searched for it.
    "voice", "note", "notes", "machine", "translation", "differ", "their",
    "own", "word", "above", "rule",
})


def _search_words(text: str) -> set:
    """The words of a name / caption / query, lowercased, plural 's' stripped,
    the stop-words and 1–2 letter fragments dropped."""
    out = set()
    # Accents folded first: "étole" was the word "tole", "cálice" two
    # fragments (core/vernacular).
    for t in re.findall(r"[a-z0-9]+", _vernacular.fold(text)):
        if len(t) < 3 and not t.isdigit():
            continue
        if t in _SEARCH_STOP:
            continue
        if t.endswith("s") and len(t) > 3:
            t = t[:-1]
        # ONE word for one finish (owner, 2026-09-25: "gold trays" found the
        # Gold BREAD tray and never the GOLDEN Communion Tray): golden is gold,
        # glasses are glass, aluminum is aluminium.
        out.add(_SEARCH_STEM.get(t, t))
    return out


_SEARCH_STEM = {"golden": "gold", "glasse": "glass", "aluminum": "aluminium",
                "gilded": "gold", "wood": "wooden"}


def _search_tokens(query: str) -> set:
    return _search_words(query)


# A price the model copies into an item ("Pectoral Cross, $25") restates the row
# it already found; it is not a variant.
_ITEM_PRICE = re.compile(
    r"[$€£]\s*\d[\d,.]*|\b(?:usd|kes|ksh|zmw)\s*\d[\d,.]*"
    r"|\b\d[\d,.]*\s*(?:usd|kes|ksh|zmw|dollars?|shillings?|bob)\b", re.IGNORECASE)


def _stock_rows_named(item: str, catalog: list) -> list:
    """The catalogue rows an availability question names IN FULL, when every one
    of them is a STOCK piece (not made to order) — [] otherwise.

    Every row is sold as available (sourcing gaps are flagged at order time,
    never to the customer), so "let me confirm the Aluminium Tray with the
    team" asks a question the catalogue already answered — and the team's
    answer often never came (owner review, 2026-10-29: a Zambian church left
    waiting on a tray we sell every week). Narrow on purpose — a wrong "it's
    available" is worse than a needless check:
      · every word of the item must be the row's own (a colour, a size,
        "urgently", "as in their photo", "packed separately" keeps the check);
      · the item must NAME the row — more than half of its name's words
        ("golden communion cups" names no chalice, "bibles" no NIV Bible);
      · a word we cannot read (another script: "Об'єм … для Chalice Cup")
        keeps it — it may be the real question;
      · a made-to-order row keeps it: the team looks for a READY piece."""
    text = _ITEM_PRICE.sub(" ", _canonical(item or "", catalog)).lower()
    if any(ch.isalpha() and not ch.isascii() for ch in _vernacular.fold(text)):
        return []

    def _named(words: set) -> set:
        return {w for w in words if not w.isdigit()}

    for q in dict.fromkeys((text, _vernacular.to_hub(text))):
        toks = _named(_search_tokens(q))
        if not toks:
            continue
        rows = []
        for p in catalog:
            name_words = _named(_search_words(p.get("name") or ""))
            if not name_words:
                continue
            # Name and category only: an alias ("tray with cups") let "golden
            # communion cups" read as the Golden Communion Tray.
            words = name_words | _search_words(p.get("category") or "")
            if toks.issubset(words) and 2 * len(toks & name_words) > len(name_words):
                rows.append(p)
        if rows:
            return [] if any(p.get("is_producible") for p in rows) else rows
    return []


def _enquiry_candidates(subject: str, catalog: list) -> tuple[list, list]:
    """Exact current identities for a qualified single-item request.

    Category words and different aliases must never be assembled into evidence
    that a product has a requested configuration. A complete Hub name or
    individual exact Hub alias is evidence. Unknown qualifiers stay unknown.
    """
    translated = _vernacular.to_hub(subject)
    variants = (_search_words(subject), _search_words(translated))
    if (not variants[0] or any(ch.isalpha() and not ch.isascii()
                              for ch in _vernacular.fold(translated))):
        return [], []
    exact = []
    hints = []
    for product in catalog:
        name = str(product.get("name") or "")
        if not name or product.get("catalogue_stale"):
            continue
        words = _search_words(name)
        aliases = [_search_words(str(alias)) for alias in
                   (*(product.get("aliases") or []), *(product.get("translated_names") or []))]
        if any(tokens and (tokens == words or
                (tokens.issubset(words) and 2 * len(tokens) > len(words)) or
                tokens in aliases) for tokens in variants):
            exact.append(product)
            continue
        overlap = max(len(tokens & words) for tokens in variants)
        if overlap >= 2:
            hints.append((overlap, name))
    hints.sort(key=lambda hint: (-hint[0], hint[1]))
    return exact, list(dict.fromkeys(name for _, name in hints))[:3]


def _enquiry_hold(ctx: ToolContext, hints: list | None = None, **extra) -> dict:
    ctx.enquiry_unresolved = True
    ctx.enquiry_ambiguous = bool(extra.get("ambiguous_matches"))
    if ctx.enquiry_ambiguous:
        return {"count": 0, "currency": ctx.currency, "results": [],
                "confirmation_required": True, "clarification_required": True,
                "subject": ctx.enquiry_subject, "candidate_hints": hints or [], **extra,
                "note": "Multiple complete Hub matches. Ask the customer which item they mean; "
                        "do not quote until they select one. No staff check is needed yet."}
    return {"count": 0, "currency": ctx.currency, "results": [],
            "confirmation_required": True, "subject": ctx.enquiry_subject,
            "candidate_hints": hints or [], **extra,
            "note": "No single current Hub item matching the complete request is verified. "
                    "Candidate hints are partial names for staff only. Do not quote or show them. "
                    "Use check_availability with the complete requested item."}


async def _search_catalog(args: dict, ctx: ToolContext) -> dict:
    # A customer can tell us where they are mid-conversation ("Kenyan money plz")
    # — the model then re-fetches with currency="KES"/"USD" instead of being
    # trapped by the channel default (Meta defaults to USD).
    cur = (args.get("currency") or "").upper()
    held_currency = None
    if cur in ("KES", "USD", "ZMW") and cur != ctx.currency:
        if ctx.market_locked:
            held_currency = cur
        else:
            # The whole turn switches — the cart, the quotation and the order that
            # follow in the same turn used to keep the channel's default currency.
            ctx.currency = cur
    # Resolve a specific alias using the current Hub product identities.
    try:
        catalog = await svc.catalog_items(ctx.db, ctx.redis)
    except Exception:
        if not ctx.enquiry_subject:
            raise
        _log.info("bounded enquiry: catalogue unreadable", exc_info=True)
        return _enquiry_hold(ctx, catalogue_unavailable=True)
    ctx.said_once_catalog = catalog or []
    raw_query = str(ctx.enquiry_subject or args.get("query") or "").lower().strip()
    enquiry_exact = None
    if ctx.enquiry_subject:
        enquiry_exact, hints = _enquiry_candidates(raw_query, catalog or [])
        if len(enquiry_exact) != 1:
            ambiguous = len(enquiry_exact) > 1
            if ambiguous:
                hints = [str(product.get("name")) for product in enquiry_exact[:3]]
            return _enquiry_hold(ctx, hints, catalogue_unavailable=not bool(catalog),
                                 ambiguous_matches=ambiguous)
        ctx.enquiry_unresolved = False
        ctx.enquiry_ambiguous = False
    from app.core.synonyms import unique_alias_in
    query = _canonical(raw_query, catalog).lower().strip()
    if query == raw_query:
        alias_name = unique_alias_in(raw_query, catalog)
        if alias_name:
            query = alias_name.lower().strip()
    if not catalog:
        return {"count": 0, "currency": ctx.currency, "results": [],
                "catalogue_unavailable": True,
                "note": "Current Hub facts cannot be retrieved. Ask staff to confirm the requested details."}
    exact_parent = selected_variant = None
    if ctx.compact_catalog and enquiry_exact is None:
        from app.agent.catalog_projection import exact_selection
        exact_parent, selected_variant, error = exact_selection(catalog, raw_query, args.get("variant") or "")
        if error:
            return {"count": 0, "currency": ctx.currency, "results": [], "note": error}
    # An offer the owner declared (services/promotions). Fetched once per
    # search, and priced by CODE below — a model doing 10% off 130 in its head
    # is how a customer gets quoted 118.
    from app.services import promotions as promo
    campaign = await promo.campaign_now(ctx.redis)
    # WORDS, not substrings, and no stop-words (owner, 2026-09-21). A caption's
    # lead words used to reach this search — "We have restocked Tallits at…",
    # "Our client from South Africa gave us this…" — and the any-token fallback
    # matched "at" inside "boat", "we" inside "jewel", "us" inside "usher": a
    # tallit post was sold anointing oil, a dress design a bell. A token now
    # matches a whole word of the name / category / aliases (plural-tolerant),
    # and the little words that carry no product are dropped before matching.
    from app.services.post_catalog import is_set_row, set_components
    from app.core import companions as _companions
    def _words(p: dict) -> set:
        return _search_words(" ".join([p.get("name", ""), p.get("category", ""),
                                       " ".join(p.get("aliases") or []),
                                       " ".join(p.get("translated_names") or [])]))

    # The customer's own words, read as the catalogue's (core/vernacular): a
    # "kasoki", a "plateau de communion", "vasitos" — words that matched no
    # hub row and came back empty. The hub's own names and aliases come
    # first: when the words as asked already find rows ("divai ya ushirika"
    # is the hub's alias for Devai), they are searched as asked. The query
    # as asked is kept for the log.
    toks0 = _search_tokens(query)
    vquery = query
    if not (toks0 and any(toks0.issubset(_words(p)) for p in catalog)):
        vquery = _vernacular.to_hub(query)
    toks = _search_tokens(vquery)
    # A query made ONLY of little words ("our client from south africa gave us
    # this") names nothing: say so, rather than answering with the whole shelf
    # the way an empty query (a browse) does.
    only_stop_words = bool(re.findall(r"[a-z0-9]+", vquery)) and not toks
    if only_stop_words and exact_parent is None:
        return {"count": 0, "currency": ctx.currency, "results": [],
                "note": "no product words in the query — nothing to match; ask which "
                        "item they mean, or search by the item's name"}

    def _hay(p: dict) -> set:      # kept name: the word-set the fallback scores
        return _words(p)

    def hit(p: dict) -> bool:
        return toks.issubset(_words(p)) if toks else True

    def _kes(p: dict) -> tuple[int, float]:
        # CHEAPEST FIRST (owner, 2026-09-16): among equal matches the humblest
        # piece leads — people say "the cheapest" and then climb. Unpriced
        # rows go last.
        try:
            v = float(p.get("price") or 0)
        except (TypeError, ValueError):
            v = 0.0
        return (0, v) if v > 0 else (1, 0.0)

    # Hub-declared families and aliases are the only range membership source.
    # A more specific product name or alias is handled by the ordinary search.
    rng = _range_for(raw_query, catalog) if exact_parent is None else None
    # A shared translated phrase can match some product aliases before the
    # lexical search translates it. Still resolve the declared family, while
    # preserving any specific current Hub alias or exact product name.
    exact_name = any(_vernacular.fold(p.get("name")) == _vernacular.fold(raw_query) for p in catalog)
    if exact_parent is None and query == raw_query and not exact_name:
        translated = _vernacular.to_hub(raw_query)
        translated_range = _range_for(translated, catalog)
        if not rng:
            rng = translated_range
        elif translated_range and translated_range["family_key"] != rng["family_key"]:
            # A contextual translation can consume a misleading noun as
            # part of a longer phrase. Prefer the meaning of that phrase.
            translated_words = " ".join(re.findall(r"[^\W_]+", translated))
            if raw_query != rng["term"] and not re.search(
                    r"(?<!\w)" + re.escape(rng["term"]) + r"(?!\w)", translated_words):
                rng = translated_range
    family_note = None
    if enquiry_exact is not None:
        matched = enquiry_exact
    elif exact_parent is not None:
        matched = [exact_parent]
    elif query != raw_query and not rng:
        matched = [p for p in catalog if str(p.get("name") or "").casefold() == query.casefold()]
    elif rng:
        matched = _range_members(rng, catalog)
        if matched:
            family_note = {
                "range": rng["name"],
                "order": "CHEAPEST FIRST — these rows are already in that order; "
                         "list them from the humblest up, each with its own hub "
                         "price, and let them climb",
                "stay_in_range": "Show only the Hub-declared members of this family or subset.",
                "matched_family_alias": rng["term"],
                "total_matches": len(matched),
            }
    else:
        # The row whose NAME carries the most of their words leads ("silver
        # communion tray" is the Silver Communion Tray, not the Silver Bread
        # Tray that the category word "Communion" lets in); among equals, the
        # cheapest first.
        def _name_hits(p: dict) -> int:
            name = (p.get("name") or "").lower()
            return sum(t in name for t in toks)
        exact_query = " ".join(vquery.split())
        matched = sorted([p for p in catalog if hit(p)],
                         key=lambda p: (" ".join(str(p.get("name") or "").casefold().split()) != exact_query,
                                        -_name_hits(p), _kes(p)))
    spelled = {}
    if not matched and toks and not rng:
        # A word no hub row carries is often a word misheard or misspelt
        # ("prayer sholl", "sprinkle", "chausable", a transcription slip):
        # the closest catalogue word, when it is close, is searched instead —
        # and SAID, so the agent confirms rather than presumes.
        spelled = _closest_words(toks, catalog)
        if spelled:
            toks2 = {spelled.get(t, t) for t in toks}
            matched = sorted([p for p in catalog if toks2.issubset(_words(p))],
                             key=lambda p: (-sum(t in (p.get("name") or "").lower() for t in toks2),
                                            _kes(p)))
            if matched:
                toks = toks2
            else:
                spelled = {}
    partial = False
    if not matched and len(toks) > 1:
        # All-token match found nothing ("clerical shirt", "cassock set") — fall
        # back to any-token so the model gets candidates instead of a dead end,
        # best matches (most WORDS hit) first, the cheapest among equals. These
        # rows are PARTIAL matches and say so: the model confirms the item
        # before quoting, and no canned reply is ever built from them.
        # Among equal word-counts the row whose NAME carries the words leads
        # (owner, 2026-09-25: "gold trays with holes…" led with the Gold
        # bread tray over the Golden Communion Tray), then the cheapest.
        def _in_name(p: dict) -> int:
            return len(toks & _search_words(p.get("name") or ""))
        scored = [(len(toks & _hay(p)), p) for p in catalog]
        matched = [p for s, p in sorted(scored, key=lambda x: (-x[0], -_in_name(x[1]), _kes(x[1])))
                   if s > 0]
        partial = bool(matched)

    from app.core.catalog_metadata import requested_quantity, quantity_terms
    request = requested_quantity(ctx.customer_words, matched, context_messages=ctx.catalog_quantity_context)
    results = []
    for p in matched:
        mto = bool(p.get("is_producible"))          # the storefront's own definition
        row = {
            "name": p.get("name"),
            "sku": p.get("sku"),
            "product_id": p.get("hub_product_id"),
            "category": p.get("category"),
            "made_to_order": mto,
            # Stock is an internal SOURCING concern, never a sales answer: the
            # business produces and sources on demand, so every item is sold as
            # available and no counts are ever exposed to the model. A hub
            # shortfall is flagged to the team at order time (_sourcing_gaps).
            "availability": "available",
        }
        row["price"] = _to_display(p.get("price"), ctx, p.get("price_usd"),
                                   prices=p.get("prices"))
        row["currency"] = ctx.currency
        if partial:
            row["match"] = "partial"
            row["caution"] = ("only SOME of their words match this row — confirm it "
                              "is the item they mean (or what the photo shows) before "
                              "you quote it; never present a partial match as THE item")
        # An unpriced hub row (e.g. "Bread container", KES 0 — no price set)
        # must NEVER surface as 0 or "free". Strip the number and say why, so
        # the model confirms with the team instead of quoting nothing-money.
        try:
            _pv = float(row["price"])
        except (TypeError, ValueError):
            _pv = None
        if not _pv or _pv <= 0:
            row["price"] = ""
            row["price_status"] = ("no price set in the hub — NEVER quote 0 or "
                                   "'free'; call check_availability, tell them "
                                   "you're confirming the price, keep selling "
                                   "the rest")
        # A PACK good priced like a single piece. KES 10 for "Plastic Communion
        # Cups" is the per-cup price; there is no pack on this row. A customer
        # was told "KES 10 per pack of 50" because the number was real and the
        # pack size was invented. The price stays — it is true per piece — but
        # it is labelled, and inventing a pack from it is forbidden.
        from app.services.price_audit import looks_per_piece
        if looks_per_piece(p) and row["price"] != "":
            row["unit"] = "per piece"
            row["price_status"] = ("Hub identifies this as one piece. Quote "
                                   f"'{_fmt_price(row['price'], ctx.currency)} each'. "
                                   "If they supplied a quantity, quote the calculated total. "
                                   "Only state a pack size when Hub supplies it.")
        # THE OFFER — held, not spent. `price` stays the LIST price, because
        # most customers buy at it and never ask; leading with a discount gives
        # away margin on every one of them. This block is the card Neema holds
        # until it buys her something (see `apply_offer`), with the arithmetic
        # already done so that when she plays it the number is right.
        if campaign and promo.applies_to(campaign, p) and isinstance(row.get("price"), (int, float)) \
                and getattr(settings, "offer_price_after_grant", False):
            # Owner's policy 1 (2026-11-20): a discount is authorised and
            # recorded BEFORE it is quoted, and inactivity does not earn it.
            # The writer learns an offer exists, not its figure: apply_offer
            # grants it, records it and hands back the exact price.
            row["offer_available"] = {
                "name": campaign["name"], "ends_on": campaign["ends_on"],
                "hold": ("DO NOT mention this yet. Quote `price`. Only when they ASK for a "
                         "discount or balk at the price, call `apply_offer` with this item: "
                         "it grants the offer, records it and gives you the exact figure. "
                         "Never state a discount or a reduced price before that call "
                         "succeeds. A customer who has simply gone quiet has not earned it."),
            }
        elif campaign and promo.applies_to(campaign, p) and isinstance(row.get("price"), (int, float)):
            _off = promo.offer_price(campaign, row["price"])
            if _off is not None:
                row["offer_available"] = {
                    "name": campaign["name"],
                    "percent": campaign["percent"],
                    "list_price": row["price"],
                    "offer_price": _off,
                    "ends_on": campaign["ends_on"],
                    "hold": ("DO NOT mention this yet. Quote `price`. Play it "
                             "only when it can close the sale — they ask for a "
                             "discount, they balk at the price, or they have "
                             "gone quiet after a quote — and then call "
                             "`apply_offer` first."),
                    "say_when_played": (
                        f"{campaign['name']}: {campaign['percent']}% off — "
                        f"{_fmt_price(row['price'], ctx.currency)}, now "
                        f"{_fmt_price(_off, ctx.currency)}"),
                }

        # The hub's enriched product copy (fabric, embroidery, care, contents) —
        # this is what makes Neema's product talk SPECIFIC instead of generic.
        details = (p.get("description") or "").strip()
        if details:
            row["details"] = details[:260]
        # A SET IS PRICED AS ITS TOTAL (owner, 2026-09-21): a hub set row is ONE
        # price for everything in it — the row says so, and what it comes with.
        if is_set_row(p):
            row["set"] = {
                "comes_with": set_components(p, catalog),
                "note": ("ONE hub row priced as a whole set — quote `price` for the "
                         "complete set and say what it comes with; never one piece's "
                         "price as the set's"),
            }
            from app.agent.said_once import set_key
            if set_key(p, row["set"]["comes_with"], catalog) in (getattr(ctx, "said", None) or ()):
                # SAID ONCE (audit, 2026-11-05): the contents were already told
                # this customer — the set is now "the set".
                row["set"]["already_told"] = True
                row["set"]["note"] = ("ONE hub row priced as a whole set — its contents were "
                                      "ALREADY told this customer: say 'the set' and its price, "
                                      "do not list the pieces again unless they ask what is in it")
            # Each piece as the hub sells it ALONE, with its own price — so
            # "the cassock alone is $120; the complete set is $200" is a fact
            # in both directions (A SET IS PRICED AS ITS TOTAL).
            _pp = _companions.pieces_priced(p, catalog)
            if _pp:
                row["set"]["pieces_priced"] = [
                    {"piece": e["piece"], "row": e["row"].get("name"),
                     "price": _to_display(e["row"].get("price"), ctx, e["row"].get("price_usd"),
                                          prices=e["row"].get("prices"))}
                    for e in _pp[:6]]
        else:
            # This piece is also sold inside a set: name the set and its price
            # when they ask about the piece under a set (never one piece's
            # price as if it were the whole).
            _ps = _companions.part_of_set(p, catalog)
            if _ps is not None:
                row["part_of_set"] = {
                    "name": _ps.get("name"),
                    "price": _to_display(_ps.get("price"), ctx, _ps.get("price_usd"),
                                         prices=_ps.get("prices")),
                    "comes_with": set_components(_ps, catalog),
                    "note": ("also sold inside this set — under a set post, or when they "
                             "ask about the piece and the set, give the piece's own price "
                             "AND the set's total in one reply"),
                }
                from app.agent.said_once import set_key
                if set_key(_ps, row["part_of_set"]["comes_with"], catalog) in (getattr(ctx, "said", None) or ()):
                    row["part_of_set"]["already_told"] = True
                    row["part_of_set"]["note"] = ("also sold inside this set, whose contents this "
                                                  "customer was already told — name the set and "
                                                  "its price only when they ask about it")
        # THE COMPANION MAP, grounded (owner, 2026-09-26): what a buyer of this
        # item completes it with — the humblest hub row of each companion kind
        # with its price, so the ONE suggestion (after their need is settled)
        # is a fact, never a guess. The first rows only: those are the ones
        # that get quoted.
        if len(results) < 3:
            _gw = _companions.goes_with(p, catalog)
            if _gw:
                row["goes_with"] = [
                    {"name": g.get("name"),
                     "price": _to_display(g.get("price"), ctx, g.get("price_usd"),
                                          prices=g.get("prices"))}
                    for g in _gw]
                row["goes_with_note"] = ("the natural companions, cheapest of each kind — "
                                         "ONE of them may be your one suggestion once the "
                                         "order for THIS item is settled, at the price shown; "
                                         "never before the price of what they asked for")
        # The workshop's own measurement spec for THIS item (production items
        # carry it in the hub) — the source of truth for WHAT to ask when
        # measuring. Compacted to one line; required figures lead.
        specs = p.get("measurements") or []
        if specs:
            req = [s.get("name") for s in specs if s.get("required") and s.get("name")]
            opt = [s.get("name") for s in specs if not s.get("required") and s.get("name")]
            unit = (specs[0].get("unit") or "").strip().lower()
            unit = "inches" if unit in ("in", "inch", "inches") else unit
            needed = ", ".join(req) if req else ""
            if opt:
                needed = (needed + f" (+ optional: {', '.join(opt)})").strip()
            if needed:
                row["measurements_needed"] = needed + (f" — in {unit}" if unit else "")
        # Variants each carry their OWN price (a Thurible in S ≠ L). Surface them
        # so the agent quotes the exact size/colour the customer wants — and a
        # price range when they haven't chosen yet — instead of one flat number.
        variants = p.get("variants") or []
        if variants:
            # One line per DISTINCT variant (the hub can repeat a variant six
            # times under one label — six "Straight Collar" rows at one price
            # said nothing about the six sizes).
            from app.core.variants import variant_label as _vlabel
            _vseen: dict[tuple, int] = {}
            row["variants"] = []
            for v in variants:
                _lab = v.get("label") or _vlabel(p.get("name"), v)
                _opts = v.get("attributes") or v.get("name")
                _vp = _to_display(v.get("price_kes"), ctx, v.get("price_usd"),
                                  prices=v.get("prices"))
                _key = (_lab.lower(), _vp)
                # ONE name for a variant (core/variants): quote it and pass it
                # (or the SKU) to the cart exactly as shown.
                variant_row = {"label": _lab, "options": _opts, "sku": v.get("sku"),
                               "variant_id": v.get("variant_id"), "price": _vp}
                if _key in _vseen:
                    # A label/price duplicate normally adds nothing. If the
                    # customer selected an exact SKU, preserve that identity
                    # instead of its indistinguishable sibling.
                    if v is selected_variant:
                        row["variants"][_vseen[_key]] = variant_row
                    continue
                _vseen[_key] = len(row["variants"])
                row["variants"].append(variant_row)
            # A size L cassock is in the offer exactly as much as the size S.
            # Each variant carries its own held figure; `price` stays list here
            # too, for the same reason it does above.
            if row.get("offer_available"):
                for vr in row["variants"]:
                    _vo = promo.offer_price(campaign, vr["price"]) \
                        if isinstance(vr.get("price"), (int, float)) else None
                    if _vo is not None:
                        vr["offer_price"] = _vo
            prices = [vr["price"] for vr in row["variants"] if isinstance(vr["price"], (int, float))]
            if prices and min(prices) != max(prices):
                row["price_range"] = {"from": min(prices), "to": max(prices)}
                if row.get("offer_available"):
                    # The card on a varied product: the played line names the
                    # chosen variant's figures, never the base row's.
                    _lo = promo.offer_price(campaign, min(prices))
                    row["offer_available"]["say_when_played"] = (
                        f"{campaign['name']}: {campaign['percent']}% off — the exact "
                        "figure is the chosen variant's `offer_price` (from "
                        f"{_fmt_price(min(prices), ctx.currency)}, now "
                        f"{_fmt_price(_lo, ctx.currency) if _lo is not None else '—'}, "
                        "for the smallest); name the variant with its two figures")
                row["price_note"] = ("price depends on the variant — quote the one the "
                                     "customer picks, or give the range and ask")
                row["variant_note"] = (
                    "ONE short line before they choose: "
                    f"'from {_fmt_price(min(prices), ctx.currency)} by size/colour — which "
                    "would you like?'; after they choose, that variant's own price. NEVER "
                    "one flat price for all of them.")
            elif prices:
                # Every variant carries ONE figure in the hub. That may be a
                # placeholder (owner, 2026-09-25: the collar's six sizes were all
                # $10 in the hub while the 8-inch is $3.50 and the 10-inch $4) —
                # so the price is said once, for the variant they choose, and the
                # sentence "all sizes are the same price" is never spoken.
                row["variant_note"] = (
                    "the hub shows one figure for every variant: ask which size/colour "
                    "they want, then quote that variant. NEVER say 'all sizes / colours "
                    "are the same price' — quote the price once, for their choice.")
        # ASK ONLY WHAT THE HUB CANNOT ANSWER (owner, 2026-09-15): the row says
        # which questions the order still needs, so a stock tray is never asked
        # its colour and a made-to-order cassock always is.
        if mto:
            row["ask_next"] = ("made to order — the open details are the customer's: ask "
                               "the colour first, then the size or measurements "
                               "(measurements_needed), then how many and how soon — ONE "
                               "per reply, the first still open ('Kindly place your order "
                               "— which colour would you like?'); measurements after the "
                               "yes, never before the price")
        elif variants:
            row["ask_next"] = ("stock item with a FIXED set of options (see variants) — "
                               "offer those options by name, never an open 'which "
                               "colour?'; then how many, how soon and the delivery city — "
                               "one per reply")
        else:
            row["ask_next"] = ("stock item — every detail is fixed and in `details` (colour "
                               "in the name, capacity, pack size): state them, never ask "
                               "colour or size; ask only how many, how soon and the "
                               "delivery city — one per reply")
        if request and not partial:
            terms = quantity_terms(p, row.get("price"), request)
            if variants:
                for variant in row["variants"]:
                    variant.update(quantity_terms(p, variant.get("price"), request))
                row["requested_quantity"] = request[0]
            else:
                row.update(terms)
            row["ask_next"] = (
                "Quantity already supplied. Give the calculated total for each matching option, "
                "using the precise selling unit and currency. Ask which option they prefer "
                "and offer a formal quotation. Confirm any unknown pack conversion or variant first."
            )
            if family_note and len(matched) > 1:
                row["comparison_option"] = True
        results.append(row)
        # Remember the FULL hub row (it has `slug`) so the caller can link to the
        # exact product the agent priced — the model's row above omits the slug.
        if p.get("slug"):
            ctx.seen_products.append(p)
        if partial:
            ctx.partial_products.add(p.get("id"))
        elif p.get("id") in ctx.partial_products:
            ctx.partial_products.discard(p.get("id"))      # found again as a full match
        if len(results) >= 8:
            break
    if not results and query and not ctx.read_only:
        # Nothing in the catalogue answers this. That's unmet demand — the most
        # valuable thing a shop can learn — so log it instead of losing it.
        # (Skipped in read-only/draft mode: previews must write nothing.)
        from app.services import demand
        try:
            pid = await _person_id_of(ctx)
        except Exception:
            pid = None
        await demand.record(ctx.db, query, kind="no_match", channel=_channel_label(ctx),
                            wa_id=ctx.wa_id, person_id=pid)
    out = {"count": len(results), "currency": ctx.currency, "results": results}
    if selected_variant is not None:
        # Preserve all server evidence. The writer projection can display the
        # exact matching variant by these identifiers without copying siblings.
        selected_rows = [v for p in results if p.get("product_id") == exact_parent.get("hub_product_id")
                         for v in p.get("variants") or []
                         if v.get("variant_id") == selected_variant.get("variant_id")
                         and v.get("sku") == selected_variant.get("sku")]
        if len(selected_rows) != 1:
            return {"count": 0, "currency": ctx.currency, "results": [],
                    "note": "The selected variant's price could not be identified. Confirm the exact item before quoting."}
        evidence = selected_rows[0]
        out["selected_variant"] = {"product_id": exact_parent.get("hub_product_id"),
                                   "variant_id": evidence["variant_id"], "sku": evidence["sku"],
                                   "label": evidence["label"], "price": evidence["price"],
                                   "currency": ctx.currency}
    if held_currency:
        out["currency_note"] = (
            f"This customer's currency is {ctx.currency} — set by their number or "
            f"their record, not a guess — so these prices are in {ctx.currency}. "
            f"Quote {ctx.currency} only; never {held_currency}.")
    if family_note:
        family_note["remaining_count"] = len(matched) - len(results)
        if family_note["remaining_count"]:
            family_note["more_note"] = (
                "More Hub options match this family. State that these are the first options "
                "and ask which type, finish or other detail they prefer."
            )
        out["range"] = family_note
    if request and results:
        if family_note and len(results) > 1:
            ctx.comparison_pending = True
        out["quotation_note"] = ("Use each option’s quantity, unit price and line total. Options are alternatives; "
                                 "get the customer’s selection before preparing a quotation or adding items to cart.")
    if spelled and results:
        heard = ", ".join(f"'{a}' as '{b}'" for a, b in spelled.items())
        out["spelling"] = (f"no row carries their exact word — read {heard} (the closest "
                           "catalogue word). Name the item back to them ('the Prayer Shawl?') "
                           "as you quote it; if they meant something else, ask")
    return out


def _closest_words(toks: set, catalog: list[dict]) -> dict:
    """{their word: the catalogue word it is closest to} for each word no hub
    row carries — only a near-miss of a word in a hub product NAME ("sprinkle"
    → sprinkler, "charlice" → chalice, "cinture" → cincture, "tallith" →
    tallit): six letters or more, the same first two letters, ≥ 0.9 alike.
    Measured on every word customers typed (2026-10-05): aliases and
    categories bent ordinary words onto goods ("professional" → processional,
    "super" → supper, "wristband" → waistband), and a word for a thing we do
    not stock ("blanket", "shoes", "rosary") must never be bent at all."""
    import difflib
    names: set = set()
    vocab: set = set()
    for p in catalog:
        names |= _search_words(p.get("name") or "")
        vocab |= _search_words(" ".join([p.get("name", ""), p.get("category", ""),
                                         " ".join(p.get("aliases") or [])]))
    out = {}
    for t in toks:
        if t in vocab or len(t) < 6 or t.isdigit():
            continue
        pool = sorted(w for w in names if len(w) >= 4 and w[:2] == t[:2])
        near = difflib.get_close_matches(t, pool, n=1, cutoff=0.9)
        if near:
            out[t] = near[0]
    return out


async def _cart_display(cart: dict, ctx: ToolContext) -> tuple[list, object]:
    """Cart items + total in the customer's display currency, preferring the
    hub's own price in that currency.

    KES customers get the raw items and cart_total untouched. For USD/ZMW we
    map each line to the hub's price in that currency (the line's own `prices`
    map, then the catalogue's; KES/rate as the last fallback), convert per
    line, and sum the converted lines so the shown total matches the shown
    unit prices. The catalogue is only loaded for the non-KES path (and it's
    cached), so the common Kenyan turn does no extra work."""
    # `in_stock`/`price_usd`/`prices` on a cart line are internal bookkeeping —
    # never shown to the model (in_stock feeds the sourcing flag; the price
    # fields feed non-KES display; variant_id is the line's identity).
    _hidden = ("in_stock", "price_usd", "prices", "variant_id")
    items = [{k: v for k, v in i.items() if k not in _hidden} for i in cart.get("items", [])]
    raw = cart.get("items", [])
    if ctx.currency == "KES":
        return items, cartmod.cart_total(cart)
    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    out, total = [], 0
    for i, r in zip(items, raw):
        # A stored variant may be missing a currency map (old carts). Hydrate
        # only its own exact row, never the parent or a different variant.
        parent_refs = [p for p in catalog if str(p.get("hub_product_id")) == str(i.get("hub_product_id"))]
        parent_sku = parent_refs[0].get("sku") if len(parent_refs) == 1 else None
        stored_sku = r.get("sku")
        variant_sku = stored_sku if stored_sku and (r.get("variant_id") or
                      parent_sku and stored_sku != parent_sku) else None
        row, variant = hub_client.resolve_catalog_identity(
            catalog, product_id=i.get("hub_product_id"), variant_id=r.get("variant_id"),
            variant_sku=variant_sku)
        exact = variant if variant is not None else row or {}
        line_usd = r.get("price_usd") or exact.get("price_usd")
        line_prices = r.get("prices") or exact.get("prices") or {}
        unit = _to_display(i.get("unit_price"), ctx, line_usd, prices=line_prices)
        d = dict(i)
        d["unit_price"] = unit
        out.append(d)
        try:
            total += (unit or 0) * int(i.get("qty") or 1)
        except (TypeError, ValueError):
            pass
    # To the cent only — float sums drift (0.1 × 3 = 0.30000000000000004),
    # and the total must read like the unit prices it was summed from.
    return out, money.exact(total)


async def _get_cart(args: dict, ctx: ToolContext) -> dict:
    cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
    items, total = await _cart_display(cart, ctx)
    return _with_pending({"items": items, "total": total, "currency": ctx.currency}, cart)


def _with_pending(out: dict, cart: dict) -> dict:
    """A cart result always says what is still awaiting a colleague's price —
    those pieces are part of the order though they are not in the total."""
    pending = order_sheet.pending_of(cart)
    if pending:
        out["awaiting_price"] = [order_sheet.pending_words(p) for p in pending]
        out["awaiting_price_note"] = ("These pieces are part of the order but are NOT in the total: "
                                      "a colleague is pricing them. Never give the total as the whole "
                                      "order, and never replace them with a catalogue product.")
    return out


async def _said_in_record(ctx: ToolContext) -> list[str]:
    """Where a removal's quote may be found: the message being answered, and
    the recent words of the customer and of any human colleague in this chat
    (a colleague's correction is authority too)."""
    said = [str(w) for w in (ctx.customer_words or ()) if w]
    try:
        from sqlalchemy import or_
        from app.models.message import Message, MsgDirection, MsgSender
        where = (Message.wa_id == ctx.wa_id) if ctx.channel == "whatsapp" else (
            (Message.channel == ctx.channel) & (Message.external_id == ctx.wa_id))
        rows = (await ctx.db.execute(
            select(Message.text).where(where)
            .where(or_(Message.direction == MsgDirection.inbound,
                       Message.sender == MsgSender.human_agent))
            .where(Message.media_type.is_(None) | (Message.media_type != "note"))
            .where(Message.text.isnot(None))
            .order_by(Message.created_at.desc()).limit(12))).scalars().all()
        said.extend(str(t) for t in rows if t)
    except Exception:
        _log.info("cart guard: record unreadable for %s", ctx.wa_id, exc_info=True)
    return said


async def _recent_customer_words(ctx: ToolContext, limit: int = 3, *, require_current: bool = False) -> list[str]:
    """The customer's own last few messages, newest first, read in a session
    of its own (the order step's reads on `ctx.db` are left exactly as they
    are). The message being answered comes first."""
    said = [str(w) for w in (ctx.customer_words or ()) if w][:limit]
    current_ids = {str(i) for i in ctx.inbound_ids} if require_current else set()
    try:
        from app.database import AsyncSessionLocal
        from app.models.message import Message, MsgDirection
        where = (Message.wa_id == ctx.wa_id) if ctx.channel == "whatsapp" else (
            (Message.channel == ctx.channel) & (Message.external_id == ctx.wa_id))
        async with AsyncSessionLocal() as db:
            query = (select(Message.id, Message.text).where(where)
                .where(Message.direction == MsgDirection.inbound)
                .where(Message.media_type.is_(None) | (Message.media_type != "note"))
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(limit))
            if not current_ids:
                query = query.where(Message.text.isnot(None))
            rows = (await db.execute(query)).all()
        if current_ids:
            if not rows or str(rows[0][0]) not in current_ids or not rows[0][1]:
                return []                 # a newer turn may have withdrawn the consent
            # A single debounced turn may contain several inbound messages.
            # The most recent actual message is the authority for assent.
            said = [str(rows[0][1])]
        for _id, t in rows:
            if t and str(t) not in said:
                said.append(str(t))
    except Exception:
        _log.info("current customer words unavailable", exc_info=True)
        if current_ids:
            return []
    return said[:limit]


async def _removal_refused(args: dict, ctx: ToolContext, cart: dict, what: str) -> dict | None:
    """A REMOVAL NEEDS THE CUSTOMER'S WORDS (owner, 2026-11-15). In the
    Melchizkek thread a correction to one garment removed another and swapped
    the style, on the model's own reading. Removing a line, clearing the cart
    or lowering a quantity now needs `customer_said` — and the quote must be
    in the record. None when the removal may go ahead."""
    quote = str(args.get("customer_said") or "").strip()
    if quote and order_sheet.quote_found(quote, await _said_in_record(ctx)):
        return None
    items, total = await _cart_display(cart, ctx)
    return _with_pending({
        "ok": False, "unchanged": True, "items": items, "total": total, "currency": ctx.currency,
        "error": (f"NOT CHANGED — {what} needs the customer's own words asking for it"
                  + (" (the words you quoted are not in what they wrote)" if quote else "")),
        "next_step": ("If the customer really asked for this, call again with `customer_said` = "
                      "their exact words. If they did not, leave the order as it is: a correction "
                      "to one piece never removes another. If you are unsure which piece they "
                      "mean, ask them that one question."),
    }, cart)


async def _hold_item(args: dict, ctx: ToolContext, cart: dict) -> dict:
    """AN ITEM WITH NO HUB PRICE GOES TO A PERSON (owner, 2026-11-15: "if she
    cannot find the price of the item … a human agent"). It stays on the order
    as awaiting a colleague's price; the team is asked; nothing takes its
    place."""
    row = order_sheet.clean_pending(args.get("description") or args.get("product"),
                                    args.get("details"))
    if row is None:
        return {"error": "describe the item to hold, in the customer's words (`description`)"}
    pending = order_sheet.pending_of(cart)
    # the same piece described again (a correction to it) changes that piece
    known = next((p for p in pending if order_sheet.same_held_item(p, row)), None)
    if known is None and len(pending) >= order_sheet.MAX_PENDING:
        return {"error": "too many items are awaiting a price — hand this order to a colleague "
                         "with handoff_to_human"}
    asked = True
    if known is not None:
        row = dict(known, **row)             # what was known stays unless said again
        known.clear()
        known.update(row)
    else:
        pending.append(row)
        if not ctx.read_only:
            try:
                res = await _check_availability(
                    {"item": order_sheet.pending_words(row), "_unpriced": True}, ctx)
                asked = bool(res.get("team_check_open"))
            except Exception:
                _log.warning("hold: team not asked for %s", ctx.wa_id, exc_info=True)
                asked = False
    cart["pending"] = pending
    cart = await cartmod.save_cart(ctx.db, ctx.wa_id, cart, ctx.channel)
    items, total = await _cart_display(cart, ctx)
    return _with_pending({
        "ok": True, "held": order_sheet.pending_words(row), "team_asked": asked,
        "items": items, "total": total, "currency": ctx.currency,
        "note": ("Kept on the order as AWAITING A COLLEAGUE'S PRICE"
                 + (" and a colleague has been asked" if asked else
                    " — the colleague could NOT be alerted: call handoff_to_human now")
                 + ". Tell the customer plainly: this piece is made to their picture, a colleague "
                   "will confirm its price here, and you have it noted exactly as they described. "
                   "Do NOT quote a price for it, do NOT offer a catalogue product in its place, "
                   "and do NOT give the total as the whole order."),
    }, cart)


async def _update_cart(args: dict, ctx: ToolContext) -> dict:
    action = (args.get("action") or "").lower()
    if action in ("add", "set") and ctx.comparison_pending:
        return {"error": "The customer has requested comparisons. Confirm which option they want before changing the cart."}
    cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
    items = cart["items"]

    if action == "clear":
        if items or order_sheet.pending_of(cart):
            refused = await _removal_refused(args, ctx, cart, "clearing the whole order")
            if refused:
                return refused
        cart = await cartmod.clear_cart(ctx.db, ctx.wa_id, ctx.channel)
        return {"ok": True, "items": [], "total": 0, "currency": ctx.currency}
    if action == "hold":
        return await _hold_item(args, ctx, cart)
    if action not in ("add", "set", "remove"):
        return {"error": f"unknown action '{action}' — use add, set, remove, clear or hold"}

    prod = (args.get("product") or "").strip()
    if not prod:
        return {"error": "product is required for add/set/remove"}
    qty = args.get("quantity")
    try:
        qty = max(int(qty), 1) if qty is not None else 1
    except (TypeError, ValueError):
        qty = 1

    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    line = hub_client.resolve_hub_line({"name": prod, "sku": prod, "qty": qty}, catalog, allow_unpriced=True)
    if not line and action in ("add", "set"):
        return {"error": f"'{prod}' not found in the catalogue", "suggestion": "call search_catalog",
                "if_no_price_exists": "an item the customer wants that the catalogue does not price "
                                      "is kept with update_cart hold — never swapped for another product"}
    if line and action in ("add", "set") and not float(line.get("unit_price") or 0):
        # An unpriced hub row is not sellable yet: a KES 0 line would reach the
        # order and the customer would hear a total that is not one.
        return {"error": f"'{line.get('name')}' has no price in the hub yet — do not quote or add it",
                "next_step": "call check_availability so the team confirms it and its price"}

    key = (line or {}).get("name") or prod

    def _is_line_of(i: dict, name: str) -> bool:
        n = i.get("name", "").lower()
        # the base name removes its variants too ("Straight Collar" takes
        # "Straight Collar — 10 inch" with it)
        return n == name.lower() or n.startswith(name.lower() + " —")

    # ONE PRODUCT, ONE LINE (2026-10-05): a line is found by WHAT it is — the
    # hub product and variant — never by the words used to name it. The same
    # tray by SKU, slug, name or alias is one line; a stored line whose label
    # has since changed is still that line. Different variants stay apart.
    ident = hub_client.line_identity(line) if line else None
    same = ([i for i in items if hub_client.cart_line_identity(i, catalog) == ident]
            if ident is not None else [])
    if action == "remove":
        if line and line.get("product_id") is not None and line.get("variant_id") is None:
            # the base product takes every variant of it with it
            pid = line["product_id"]
            gone = [i for i in items if hub_client.cart_line_identity(i, catalog)[0] == pid]
        else:
            gone = list(same)
        kept = [i for i in items if not any(i is g for g in gone)
                and not _is_line_of(i, key) and not _is_line_of(i, prod)]
        # an item awaiting a price is removed by its description
        pend = order_sheet.pending_of(cart)
        pkept = [p for p in pend if order_sheet._norm(prod) not in order_sheet._norm(p["description"])] \
            if len(kept) == len(items) else pend
        if len(kept) == len(items) and len(pkept) == len(pend):
            return _with_pending({"ok": False, "error": f"'{prod}' is not in the cart",
                                  "items": (await _cart_display(cart, ctx))[0],
                                  "currency": ctx.currency}, cart)
        mine = {str(n).lower() for n in ctx.cart_touched}
        leaving = [i for i in items if not any(i is k for k in kept)]
        if len(pkept) != len(pend) or any(str(i.get("name", "")).lower() not in mine for i in leaving):
            refused = await _removal_refused(args, ctx, cart, f"removing '{prod}'")
            if refused:
                return refused
        cart["items"] = kept
        if len(pkept) != len(pend):
            cart["pending"] = pkept
    elif action in ("add", "set"):
        had = 0
        for i in same:
            try:
                had += int(i.get("qty") or 0)
            except (TypeError, ValueError):
                pass
        if action == "add" and had:
            # A REPEAT ADD CHANGES NOTHING (owner, 2026-10-10): since 2026-08-24
            # the model re-added an item already in the cart 243 times in 97
            # conversations — usually the customer only confirming it again —
            # and every one doubled the total. The cart is left exactly as it
            # was; a different number is a `set` with the TOTAL.
            _d = order_sheet.clean_units(args.get("details"))
            if _d and _d != (same[0].get("units") or []):
                # the number stands; what is KNOWN about the pieces is updated
                same[0]["units"] = _d[:had]
                cart = await cartmod.save_cart(ctx.db, ctx.wa_id, cart, ctx.channel)
                items, total = await _cart_display(cart, ctx)
                return _with_pending({
                    "ok": True, "items": items, "total": total, "currency": ctx.currency,
                    "note": f"'{line['name']}' stays ×{had}; the details of its pieces were updated."},
                    cart)
            items, total = await _cart_display(cart, ctx)
            return _with_pending({
                "ok": True, "unchanged": True, "items": items, "total": total,
                "currency": ctx.currency,
                "note": (f"'{line['name']}' is already in the cart ×{had} — nothing was "
                         f"added. If the customer wants a different number (a second piece "
                         f"for someone else is a different number), call update_cart set "
                         f"with the TOTAL quantity they want and `details` for each piece.")}, cart)
        new_qty = qty      # set: the total; add: a line not yet in the cart
        # (an old cart may hold the same line twice: folding those is not a removal)
        _had_line = max((int(i.get("qty") or 0) for i in same), default=0)
        if action == "set" and had and new_qty < _had_line \
                and str(line.get("name", "")).lower() not in {str(n).lower() for n in ctx.cart_touched}:
            refused = await _removal_refused(
                args, ctx, cart, f"lowering '{line['name']}' from {had} to {new_qty}")
            if refused:
                return refused
        # WHO EACH PIECE IS FOR (agent/order_sheet): given → it replaces what
        # the line held; not given → what the line already held is kept.
        units = order_sheet.clean_units(args.get("details"))
        if not units and same:
            units = [u for u in (same[0].get("units") or []) if isinstance(u, dict)]
        cat = next((p for p in catalog if p.get("hub_product_id") == line["product_id"]), {})
        row = {
            "hub_product_id": line["product_id"],
            "name": line["name"],
            # Store the VARIANT sku when this line is a variant, so order-time
            # re-resolution finds the exact variant (its price + variant_id) and
            # the order total matches what was quoted.
            "sku": (line.get("variant_sku") or cat.get("sku") or ""),
            "variant_id": line.get("variant_id"),
            "qty": new_qty,
            "unit_price": line["unit_price"],
            "price_usd": line.get("unit_price_usd"),   # variant's own USD (for USD display)
            "prices": line.get("prices") or {},        # per-currency map (ZMW display)
            "in_stock": bool(cat.get("in_stock", True)),
            "made_to_order": bool(line.get("is_producible")),
        }
        if units:
            row["units"] = units[:max(new_qty, 1)] if len(units) > new_qty else units
        if not same:
            ctx.cart_touched.append(line["name"])
        if same:
            # the line keeps its place; any duplicate of it (an old cart) folds in
            first = same[0]
            items = [row if i is first else i for i in items
                     if not any(i is d for d in same[1:])]
        else:
            items.append(row)
        cart["items"] = items

    cart = await cartmod.save_cart(ctx.db, ctx.wa_id, cart, ctx.channel)
    items, total = await _cart_display(cart, ctx)
    return _with_pending({"ok": True, "items": items, "total": total, "currency": ctx.currency}, cart)


def _sourcing_gaps(cart_items: list, catalog: list) -> list[str]:
    """Lines the hub can't currently cover (out of stock, or fewer than ordered).
    The customer is NEVER told — these become a team flag so the item is sourced
    before delivery/pickup. Made-to-order lines are produced, never a gap."""
    by_id = {p.get("hub_product_id"): p for p in catalog}
    gaps = []
    for i in cart_items:
        p = by_id.get(i.get("hub_product_id"))
        if not p:
            continue
        if p.get("product_type") == "variable" and bool(p.get("is_producible")):
            continue
        try:
            qty = max(int(i.get("qty") or 1), 1)
        except (TypeError, ValueError):
            qty = 1
        avail = p.get("available_qty")
        try:
            avail = int(avail) if avail is not None else None
        except (TypeError, ValueError):
            avail = None
        if not p.get("in_stock", True):
            gaps.append(f"{i.get('name')} ×{qty} (hub: out of stock)")
        elif avail is not None and avail < qty:
            gaps.append(f"{i.get('name')} ×{qty} (hub: only {avail} on hand)")
    return gaps


def _first_name(full: str | None, fallback: str = "Customer", *, state=None) -> str:
    """The first NAME, never the title: "Pastor Moses Mwicigi" → "Moses",
    "Rt. Rev. Dr. Jane Wanjiru" → "Jane" (the hub's first_name used to be the
    first token, so a bishop was filed as "Bishop")."""
    from app.services.names import given_name
    return given_name(full, state, fallback=fallback)


def _order_fingerprint(phone: str, items: list) -> str:
    """One confirmed cart → one order: the lines' identity, order-free."""
    import hashlib as _h
    lines = sorted(f"{i.get('sku') or ''}|{str(i.get('name') or '').lower()}|{i.get('qty') or i.get('quantity') or 1}"
                   for i in (items or []))
    return _h.sha1((str(phone) + "\n" + "\n".join(lines)).encode()).hexdigest()[:16]


async def _order_identity(ctx: ToolContext):
    """(phone, first_name, person_id) to bill this order to. WhatsApp IS the
    phone. A Meta customer has only a page-scoped PSID — never a phone — so we
    use the number they shared (capture_contact stored it on their person).
    Returns phone=None when we don't have one yet: the order CANNOT be created,
    because a PSID as the hub's customer phone is exactly the phantom-contact bug."""
    if ctx.channel == "whatsapp":
        user = (await ctx.db.execute(
            select(User).where(User.wa_id == ctx.wa_id))).scalar_one_or_none()
        state = getattr(user, "state", None)
        if user is not None and user.person_id:
            from app.models.person import Person
            person = await ctx.db.get(Person, user.person_id)
            if person is not None:
                state = person.state
        name = _first_name((user.name if user else None), "WhatsApp Customer", state=state)
        # A WEB session key is not a phone. Billing an order to "web_<hash>" is the
        # phantom-contact bug the Meta path explicitly guards against — fall back
        # to the captured phone, or make the agent ask for one (phone=None).
        from app.core.phone import is_plausible_phone as _plausible
        if not _plausible(ctx.wa_id):
            captured = (user.phone if user else None)
            phone = captured.lstrip("+") if (captured and _plausible(captured)) else None
            return phone, name, (user.person_id if user else None)
        return ctx.wa_id, name, (user.person_id if user else None)

    from app.models.person import Person, Identity, Identifier
    name, phone = "Customer", None
    ident = (await ctx.db.execute(select(Identity).where(
        Identity.channel == ctx.channel,
        Identity.external_id == ctx.wa_id))).scalar_one_or_none()
    if ident is None:
        return None, name, None
    person = await ctx.db.get(Person, ident.person_id)
    if person is not None and person.display_name:
        name = _first_name(person.display_name, state=person.state)
    ph = (await ctx.db.execute(select(Identifier).where(
        Identifier.person_id == ident.person_id,
        Identifier.type == "phone"))).scalars().first()
    if ph and ph.value:
        phone = ph.value.lstrip("+")
    else:
        _users = await users_for_person(ctx.db, ident.person_id)
        u = _users[0] if _users else None
        observed = (((person.state or {}).get("reported_contact") or {}).get("phone") or {}) if person else {}
        stated = observed.get("value") if observed.get("channel") == ctx.channel else None
        if (u is not None and u.phone) or stated:
            phone = (u.phone if u is not None and u.phone else stated).lstrip("+")
            # The phone reached us but never became an Identifier — persist the
            # claim now, so the hub's plain-phone deep link (and every future
            # cross-channel match) can find this person without an order ref.
            # UNIQUE(type, value) makes a lost race harmless; check-first keeps
            # the common path quiet.
            existing = (await ctx.db.execute(select(Identifier).where(
                Identifier.type == "phone",
                Identifier.value.in_([phone, f"+{phone}"]),
            ))).scalars().first()
            if existing is None:
                ctx.db.add(Identifier(person_id=ident.person_id, type="phone",
                                      value=f"+{phone}", source="order", confidence="self_reported"))
                await ctx.db.commit()
        if u is not None and u.name and name == "Customer":
            name = _first_name(u.name, state=getattr(person, "state", None))
    return phone, name, ident.person_id


async def _create_order(args: dict, ctx: ToolContext) -> dict:
    cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
    if not cart["items"]:
        # an order whose total differed from what they accepted waits here for
        # their yes to the revised figure — the link is released on it
        revised = await _revised_total_step(ctx)
        if revised is not None:
            return revised
        return {"error": "cart is empty — add items before creating an order"}
    # AN ORDER NEEDS THE CUSTOMER'S YES (policy ORD-01; decision D4,
    # 2026-11-20). Read from the record, as a removal already is. Recorded
    # always; refused only when the policy is enforced.
    from app.agent import policy as _pol
    if not ctx.read_only:
        try:
            agreed = _pol.customer_agreed(await _recent_customer_words(ctx, require_current=True))
        except Exception:
            _log.warning("order consent could not be verified", exc_info=True)
            agreed = False
        if not agreed:
            _f = [{"policy": "ORD-01", "severity": "critical", "excerpt": "",
                   "reason": "order step called with no yes in the customer's recent words"}]
            _held = _pol.enforced(_f)
            try:
                await _pol.record(ctx.redis, _f, route=_pol.ORDER_TOOL, channel=ctx.channel, key=str(ctx.wa_id or ""))
            except Exception:
                _log.warning("order consent finding could not be recorded", exc_info=True)
            if _held:
                return {"error": "no order was created — the customer has not said yes yet",
                        "next_step": "Show them the order and its total and ask plainly whether to go "
                                     "ahead. Create the order only after they say yes."}
    _awaiting = order_sheet.pending_of(cart)
    if _awaiting:
        # NEVER A PARTIAL ORDER BY OMISSION (2026-11-15): the pieces a
        # colleague is pricing are part of what the customer asked for.
        return {"error": "no order was created — these pieces are still awaiting a colleague's "
                         "price: " + "; ".join(order_sheet.pending_words(p) for p in _awaiting),
                "awaiting_price": [order_sheet.pending_words(p) for p in _awaiting],
                "next_step": "Tell the customer a colleague is confirming the price of those "
                             "pieces and will complete the whole order with them here. Do not "
                             "place the rest without them unless the customer, in their own "
                             "words, asks to leave those pieces out (then update_cart remove, "
                             "with customer_said)."}
    _unsure = [f"{i.get('name')}: {order_sheet.unit_words(u)}" for i in cart["items"]
               for u in (i.get("units") or []) if isinstance(u, dict) and u.get("status") == "tentative"]
    if _unsure:
        return {"error": "no order was created — these pieces are recorded as not yet confirmed "
                         "by the customer: " + "; ".join(_unsure),
                "next_step": "Read the whole order back (every piece, who it is for, the total) "
                             "and ask them to confirm it. When they have, mark the pieces "
                             "confirmed (update_cart set, the same quantity, details with status "
                             "'confirmed') and call create_order again."}

    # Every order — WhatsApp, Messenger or Instagram — is billed to a real phone
    # and lands in the hub's WhatsApp Orders. No phone, no order.
    order_wa_id, first_name, order_person_id = await _order_identity(ctx)
    if not order_wa_id:
        return {"error": "no phone number for this customer yet",
                "next_step": "Warmly ask for their WhatsApp/phone number (for the order "
                             "confirmation and delivery), save it with capture_contact, "
                             "then call create_order again."}

    # WHERE THE BUYER IS decides what the hub bills them in (its
    # SellableCurrency rule): their own record first — a residence staff
    # confirmed, else what they told us — and the country of their number only
    # when the record says nothing. A Kenyan number living abroad is abroad.
    _phone_country = (resolve_country(order_wa_id) or {}).get("country_iso")
    try:
        country_iso = await _checkout.store().buyer_country(ctx.db, order_person_id) or _phone_country
    except Exception:
        _log.warning("buyer country not read for %s — using the number's", ctx.wa_id, exc_info=True)
        country_iso = _phone_country
    catalog = await svc.catalog_items(ctx.db, ctx.redis)

    # EVERY line resolves to a hub row BEFORE anything is created (owner,
    # 2026-09-26): a line that did not match used to be dropped quietly, the
    # rest ordered and the whole cart cleared — paid for less than agreed.
    resolved = [hub_client.resolve_hub_line(item, catalog) for item in cart["items"]]
    unmatched = [str(item.get("name") or item.get("product") or "item")
                 for item, line in zip(cart["items"], resolved) if line is None]
    if unmatched:
        return {"error": "no order was created — these cart lines could not be matched to a "
                         "hub product: " + ", ".join(unmatched),
                "unmatched": unmatched,
                "next_step": "search_catalog the exact hub name (or SKU) for each, fix the line "
                             "with update_cart, then call create_order again"}

    # THE CONSULTATION RIDES THE ORDER (owner, 2026-09-26): what the writer
    # collected — colour, design, deadline, delivery town, recipient — plus the
    # measurements on file, so the workshop and the rider start from it instead
    # of "confirm size/measurements with the customer".
    notes = " ".join(str(args.get("notes") or "").split())
    figures = ""
    try:
        from app.agent import measurements as _meas
        figures = _meas.describe(await _meas.get_measurements(ctx.db, ctx.wa_id, ctx.channel))
    except Exception:
        figures = ""
    # who each piece is for, its colour and its photo — from the cart's own
    # record, so the workshop gets it even when the writer's notes omit it
    _pieces = order_sheet.for_order(cart)
    # WHERE IT GOES, as the customer confirmed it — the parcel's recipient kept
    # apart from the buyer (the hub's customer is always the buyer).
    delivery = _checkout.clean_delivery(args.get("delivery"))
    _deliver_line = _checkout.delivery_words(delivery, buyer_name=first_name, buyer_phone=order_wa_id)
    order_note = "; ".join(x for x in (notes, (f"Pieces: {_pieces}" if _pieces else ""),
                                       (f"Measurements on file: {figures}" if figures else ""))
                           if x)
    # Where the parcel goes, when the notes name a country or a Kenyan town:
    # the SHIPPING destination (services/geography), kept apart from where the
    # customer is and never deciding the market. Probable, from free text.
    _ship_iso = None
    try:
        from app.core.countries import iso_from_text as _ship_from_text
        _ship_iso = (_ship_from_text(" ".join(x for x in (delivery.get("country"), delivery.get("town")) if x))
                     if (delivery.get("country") or delivery.get("town")) else None) \
            or (_ship_from_text(notes) if notes else None)
    except Exception:
        _ship_iso = None

    try:
        from app.services import promotions as _promo
        # Built from what this customer was PROMISED, not from what is running
        # now: a customer who never asked is never quietly discounted, and one
        # who was quoted the offer price still gets it after the campaign ends.
        _granted = await _promo.granted_promise(ctx.redis, ctx.channel, ctx.wa_id)
        _promise_unread = False
    except Exception:
        # The order still goes (no offer recorded beats no order created) but
        # the gap is SAID — on the order, to the model, in the log — instead
        # of a promised discount vanishing in silence (W1, 2026-11-06).
        _granted = None
        _promise_unread = True
        _log.warning("promised offer could not be read for %s — order placed without it, flagged", ctx.wa_id)
        order_note = "; ".join(x for x in (
            order_note, "PROMISED OFFER UNVERIFIED (offer store unreachable at order time) — "
                        "confirm any discount with the customer before invoicing") if x)

    # A wa_id the phone library can't validate (an Ivorian account from before
    # renumbering…) still finds the hub customer created with it when WhatsApp
    # has delivered messages from it — instead of a duplicate customer per order.
    from app.core.phone import to_e164
    from app.services.identity import whatsapp_handle_proven
    proven = (to_e164(order_wa_id) is None
              and await whatsapp_handle_proven(ctx.db, order_wa_id))

    # The total as QUOTED, in the customer's own currency — what they will hear;
    # the hub's figure below is the hub's own currency.
    shown_items, quoted_total = await _cart_display(cart, ctx)
    accepted_lines = [
        {**{key: line.get(key) for key in ("product_id", "variant_id", "quantity")},
         "unit_price": item["unit_price"]}
        for item, line in zip(shown_items, resolved)
    ]
    quote_prices = False
    try:
        from app.services import quote_followup

        quote = await quote_followup.latest_for_checkout(ctx.db, ctx.channel, str(ctx.wa_id))
    except Exception:
        _log.warning("accepted quote not read for checkout", exc_info=True)
        quote = []
    if quote and all(row.get("product_id") for row in quote):
        selection = _checkout.quote_for_cart(accepted_lines, quote, ctx.currency)
        if not selection:
            return {
                "error": "no order was created — the cart differs from the last quote",
                "order_placed": False,
                "next_step": ("Show the current cart with the exact items, quantities, currency and "
                              "total, and ask the customer to confirm it before placing the order."),
            }
        accepted_lines = [
            {**{key: row.get(key) for key in ("product_id", "variant_id", "quantity")},
             "unit_price": row["price"]}
            for row in selection
        ]
        quoted_total = money.exact(sum(row["unit_price"] * row["quantity"] for row in accepted_lines))
        quote_prices = True

    # CAN THE HUB BILL THEM IN WHAT THEY AGREED? Asked before anything is
    # created, by the hub's own rule (services/checkout.billing): an order in
    # a currency nobody accepted is never made just to be held back.
    bill = _checkout.billing(country_iso, ctx.currency)
    if bill.get("refuse"):
        return await _currency_cannot_be_billed(ctx, bill, quoted_total)

    # ── ONE CHECKOUT, ONE REQUEST ID (services/checkout) ─────────────────────
    # The attempt is written and committed BEFORE the hub is called. A timeout,
    # a second submission or a restart all find it and send the same
    # `client_request_id`, so the hub answers with the order it already made.
    fp = _checkout.fingerprint(order_wa_id, cart["items"], ctx.currency, delivery)
    try:
        how, attempt = await _checkout.begin(
            ctx.db, channel=ctx.channel, key=str(ctx.wa_id), fp=fp,
            fields={"person_id": order_person_id, "buyer_phone": order_wa_id,
                    "accepted_total": quoted_total, "accepted_currency": ctx.currency,
                    "delivery": delivery or None,
                    "request": json.loads(json.dumps(
                        {"items": cart["items"], "accepted_lines": accepted_lines, "quote_prices": quote_prices,
                         "notes": order_note, "country_iso": country_iso,
                         "source_channel": ctx.channel, "buyer_first_name": first_name},
                        default=str))})
        if how == "superseded":
            await _earlier_checkout_unanswered(ctx, attempt)
            how, attempt = "send", attempt["next"]
        if how == "send":
            how, attempt = await _checkout.take_or_wait(ctx.db, attempt)
    except Exception as exc:
        # no durable attempt, no order request
        _log.error("checkout attempt could not be recorded for %s/%s", ctx.channel, ctx.wa_id, exc_info=True)
        return await _order_failed(ctx, cart, RuntimeError(f"the checkout could not be recorded ({type(exc).__name__})"),
                                   phone=order_wa_id, quoted=(quoted_total, ctx.currency), notes=order_note)
    if how in ("replay", "done") and attempt.get("state") == _checkout.PLACED and attempt.get("result"):
        # the same checkout, already answered: the same order and the same link
        done = _shown_result(dict(attempt["result"]), attempt.get("review"))
        done["already_created"] = True
        done["note"] = ("this exact order is already placed — give them the same order number "
                        "and link again; never create it twice")
        await cartmod.clear_cart(ctx.db, ctx.wa_id, ctx.channel)
        return done
    if how != "go":
        # another submission holds it and has no answer yet (or closed it unplaced)
        return {"error": "ORDER NOT CONFIRMED YET — this order is being placed by an earlier "
                         "submission and the hub has not answered.",
                "order_placed": False,
                "rule": ("Never say it is placed and never give an order number or a link yet. "
                         "Say you are confirming their order and will share the details in a "
                         "moment; call create_order again on their next message — it will "
                         "return the same order, never a second one.")}

    request_id = attempt["client_request_id"]
    original = attempt.get("request") or {}
    if original.get("accepted_lines"):
        accepted_lines = original["accepted_lines"]
        quote_prices = original.get("quote_prices", False)
        quoted_total = attempt["accepted_total"]
    pushed, _exc = None, None
    for _try in range(2):
        try:
            pushed = await hub_client.push_pending_order(
                catalog, wa_id=order_wa_id, first_name=first_name,
                country_iso=country_iso, items=cart["items"], proven=proven,
                # The app this customer actually used, so the hub offers the right
                # contact button.
                source_channel=ctx.channel,
                # The promise itself: push_pending_order puts the percentage on the
                # lines it covers so the customer is charged what they were quoted.
                promise=_granted,
                # Everything the workshop and the rider must know, on the order.
                measurement_note=(order_note or None),
                client_request_id=request_id,
                # the currency they agreed (sent only for a customer abroad —
                # the hub refuses it for one in Kenya), and where it goes
                currency=bill.get("currency_code"), lead_note=_deliver_line,
            )
            _exc = None
            break
        except Exception as exc:
            _exc = exc
            # An answer that was lost may hide a saved order: ask ONCE more with
            # the same id — the hub returns that order instead of making another.
            _, failure_kind, _, may_exist = _hub_failure(exc)
            if _try or failure_kind == "duplicate_order" or not may_exist:
                break
            await asyncio.sleep(_checkout.RETRY_PAUSE_S)
    if _exc is not None:
        # AN ORDER THAT FAILS IS NEVER SILENT (2026-10-05): six weeks of 403s
        # reached nobody but the model, which told customers "I'm placing the
        # order now". Every failure here hands the thread and the cart to the
        # team and tells the model plainly that nothing was placed.
        _status, _kind, _reason, _may = _hub_failure(_exc)
        _refused = (_kind in ("validation", "duplicate_order")
                    or (_status is not None and 400 <= _status < 500 and _status not in (408, 409, 425, 429)))
        try:
            await _checkout.failed(ctx.db, attempt["id"], refused=_refused,
                                   why=(f"hub {_status} ({_reason})" if _status else f"{_kind} ({_reason})"))
        except Exception:
            _log.error("checkout attempt %s not updated after a failure", request_id, exc_info=True)
        return await _order_failed(ctx, cart, _exc, phone=order_wa_id,
                                   quoted=(quoted_total, ctx.currency), notes=order_note,
                                   request_id=request_id)

    hub_order_id = pushed.get("order_id")
    try:
        from app.services import hub_health
        await hub_health.record(ctx.redis, ok=True, http_status=200, source="order")
    except Exception:
        _log.info("hub order health not recorded", exc_info=True)

    # The DURABLE customer link — the hub's /order/{public_token}: their receipt
    # when paid, their checkout when not, and it never expires. The 72-hour pay
    # session is fetched only as a fallback for a hub that predates public_token.
    public_url = pushed.get("public_url")
    payment_url = None
    if not public_url:
        try:
            payment_url = await hub_client.fetch_payment_link(hub_order_id)
        except Exception as exc:
            _log.warning("payment link fetch failed for order %s: %s", hub_order_id, exc)

    # A hub shortfall never reaches the customer — it becomes a SOURCING flag in
    # the Activity log so the team buys/produces it before delivery or pickup.
    gaps = _sourcing_gaps(cart["items"], catalog)
    if gaps:
        try:
            from sqlalchemy import or_
            from app.models.conversation import Conversation
            from app.models.intercept import Intercept, InterceptAction
            conv = (await ctx.db.execute(select(Conversation).where(
                Conversation.channel == ctx.channel,
                or_(Conversation.external_id == ctx.wa_id,
                    Conversation.wa_id == ctx.wa_id)))).scalars().first()
            if conv is not None:
                ctx.db.add(Intercept(
                    conversation_id=conv.id, action=InterceptAction.flag,
                    note=f"SOURCING NEEDED — order {pushed.get('order_number') or hub_order_id}: "
                         + "; ".join(gaps)
                         + ". Customer was told it's available; please source before "
                           "delivery/pickup."))
        except Exception:
            _log.warning("sourcing flag failed for order %s", hub_order_id, exc_info=True)

    # Persist the order-event with hub linkage (feeds check_order_status + /profile
    # openOrder). Keyed on the PHONE (so a Messenger buyer's order is found again
    # on WhatsApp — one customer), tagged with the channel that actually sold it.
    #
    # IS IT WHAT THEY ACCEPTED? The hub's total and currency against the total
    # the customer said yes to — checked before any link is given.
    review = _checkout.verify_total(
        quoted_total, ctx.currency, pushed.get("total_amount"), pushed.get("currency_code"),
        ratio=1.0 if quote_prices else _checkout.expected_ratio(pushed))
    if "hub_order_items" in pushed:
        line_issue = _checkout.check_order_lines(accepted_lines, pushed, quote_prices=quote_prices)
        # A price-only change can use the existing revised-total confirmation.
        # Item/quantity changes and offsetting price changes require staff.
        if line_issue in ("items", "unreadable") or (line_issue == "line_prices" and not review):
            review = {
                "kind": "order_lines", "line_issue": line_issue,
                "accepted": {"total": quoted_total, "currency": ctx.currency},
                "hub": {"total": pushed.get("total_amount"), "currency": pushed.get("currency_code")},
            }
    _order_state = {"checkout": {
        "client_request_id": request_id,
        "origin_handle": str(ctx.wa_id),
        "accepted": {"total": quoted_total, "currency": ctx.currency},
        "buyer": {"name": first_name, "phone": order_wa_id},
        "delivery": delivery or None}}
    if review:
        _order_state["link_held"] = review["kind"]
    # THE DEAL THIS ORDER BELONGS TO (services/deals.deal_for_order): a
    # payment marks a deal won only through the order it paid.
    try:
        from app.services import deals as _deals
        _deal_id = await _deals.deal_for_order(ctx.db, channel=ctx.channel, key=str(ctx.wa_id),
                                               items=cart["items"], hub_order_id=hub_order_id)
        if _deal_id:
            _order_state["deal_id"] = _deal_id
    except Exception:
        _log.info("order %s not filed under a deal", hub_order_id, exc_info=False)
    # the hub returned an order this record already holds (the answer was
    # written here and the attempt was not closed): the same row, not a twin
    order_row = None
    try:
        _known = await _checkout.store().order_row_id(ctx.db, hub_order_id)
        order_row = await ctx.db.get(OrderEvent, _known) if _known else None
    except Exception:
        _log.warning("order record lookup failed for hub order %s", hub_order_id, exc_info=True)
    if order_row is None:
        event_id = f"{order_wa_id}_{int(datetime.now(timezone.utc).timestamp() * 1000)}"
        order_row = OrderEvent(
            id=event_id, wa_id=order_wa_id, event_type="confirmed",
            person_id=order_person_id,
            items=cart["items"], subtotal=cartmod.cart_total(cart),
            currency=pushed.get("currency_code") or "KES",
            status="pending", channel=ctx.channel,
            hub_order_id=hub_order_id, hub_order_number=pushed.get("order_number"),
            hub_currency=pushed.get("currency_code"), hub_total=pushed.get("total_amount"),
            hub_payment_url=payment_url, hub_push_status="pushed",
            hub_public_url=public_url, hub_public_token=pushed.get("public_token"),
            hub_pushed_at=datetime.now(timezone.utc),
            state=_order_state,
        )
        ctx.db.add(order_row)
    else:
        order_row.state = {**(order_row.state or {}), **_order_state}
    if _ship_iso and order_person_id is not None:
        try:
            from app.models.person import Person as _Person
            from app.services import geography as _geo
            await _geo.place(ctx.db, await ctx.db.get(_Person, order_person_id),
                             [("shipping_country", _ship_iso,
                               {"by": "order", "confidence": "probable",
                                "detail": (pushed.get("order_number") or None)})])
        except Exception:
            _log.warning("shipping country not recorded for order %s", hub_order_id, exc_info=False)

    # A short, readable ref for the link we give the customer. Postgres-backed,
    # so it survives redis loss and never expires into a bare wa.me chat.
    order_url = None
    if (public_url or payment_url) and getattr(order_row, "short_ref", None):
        from app.routers.order_link import customer_link as _customer_link
        order_url = _customer_link(order_row)
    elif public_url or payment_url:
        try:
            ref = await assign_short_ref(ctx.db, order_row)
            base = (settings.media_public_url or "").rstrip("/")
            order_url = f"{base}/api/r/{ref}" if base else (public_url or payment_url)
        except Exception:
            _log.warning("short ref failed for order %s", hub_order_id, exc_info=True)
            order_url = public_url or payment_url
    # THE ONE LINK, kept where the payment reminder, check_order_status and the
    # paid receipt look for it — it used to stay NULL whenever the hub gave the
    # durable page, so an agent order was never reminded and never re-linked.
    order_row.hub_payment_url = order_url or public_url or payment_url

    await ctx.db.commit()
    await cartmod.clear_cart(ctx.db, ctx.wa_id, ctx.channel)

    result = {
        "ok": True,
        "order_number": pushed.get("order_number"),
        "total": pushed.get("total_amount"),
        "currency": pushed.get("currency_code"),
        # what they were quoted, in THEIR currency — say this figure
        "quoted_total": quoted_total,
        "quoted_currency": ctx.currency,
        "say_total_as": f"{ctx.currency} {money.num(quoted_total) or quoted_total}",
        # ONE link for the customer: it shows the order, the amount, and every
        # payment option that works in their country. Never a product page.
        "order_url": order_url,
        "payment_url": order_url,   # legacy key — same durable destination
        "made_to_order_items": [line["name"] for line in pushed.get("production_lines", [])],
        "unmatched": pushed.get("unmatched") or [],
        "note_on_order": "; ".join(x for x in (_deliver_line, order_note) if x),
    }
    if _promise_unread:
        result["offer_unverified"] = True
        try:
            await _team_note(ctx, kind="offer_unverified",
                             title="⚠️ Promised offer could not be applied — confirm the amount",
                             text=(f"⚠️ ORDER #{pushed.get('order_number')} placed WITHOUT checking the offer this "
                                   "customer was promised (the offer store was unreachable). Please confirm any "
                                   "discount with them before invoicing; Neema has told them a colleague confirms "
                                   "the final amount."),
                             body=f"order #{pushed.get('order_number')} — {ctx.wa_id}")
        except Exception as exc:
            _log.warning("offer-unverified team note failed for %s: %s", ctx.wa_id, exc)
        result["next_step"] = ("Say the order is placed and that a colleague will confirm the final "
                               "amount with them (an offer they were promised could not be applied "
                               "automatically) — never state the total as final.")
    # AN INTERNATIONAL ORDER TELLS THE TEAM ITSELF (2026-09-26): the customer
    # pays by a transfer route a colleague confirms with them — the note and
    # the ping go out here, so Neema stays on the thread instead of a
    # handoff that muted her at the very moment of payment.
    if (ctx.currency or "KES") != "KES":
        told = await _team_note(
            ctx, kind="international_order",
            title="💱 International order — confirm the transfer route",
            text=(f"💱 INTERNATIONAL ORDER #{pushed.get('order_number')} — quoted "
                  f"{result['say_total_as']}. The customer pays by transfer (Western "
                  "Union / MoneyGram / Mukuru): please confirm the route and the amount "
                  "with them here. Neema stays on the thread."),
            body=f"order #{pushed.get('order_number')} — {ctx.wa_id}")
        result["team_told"] = told
        # Mukuru is named only where a sender can use it (prompt.MUKURU_SEND_ISO);
        # an unplaced customer keeps the full menu.
        try:
            from app.agent.prompt import MUKURU_SEND_ISO as _muk
            _iso = (country_iso or "").upper()
        except Exception:
            _muk, _iso = set(), ""
        _rails = ("Western Union, MoneyGram or Mukuru" if (not _iso or _iso in _muk)
                  else "Western Union or MoneyGram")
        result["next_step"] = ("Give the order number and the order link (it shows the amount "
                               "and the payment options for their country); ask which transfer "
                               f"method suits them — {_rails} — and say a "
                               "colleague confirms the route and the amount with them. If they have "
                               "already chosen Western Union or MoneyGram, say the receiving details "
                               "follow in the next message (they are sent automatically — never type "
                               "them). Stay in the conversation; never present the KES M-Pesa link "
                               "as their way to pay.")
    result["client_request_id"] = request_id
    if review:
        await _total_differs(ctx, review, pushed)
    # The answer is now on record: the same checkout asked again gets THIS,
    # with no second call to the hub.
    try:
        await _checkout.placed(ctx.db, attempt["id"],
                               result=json.loads(json.dumps(result, default=str)),
                               hub_order_id=hub_order_id, hub_order_number=pushed.get("order_number"),
                               review=review)
    except Exception:
        # the order exists and is recorded; a retry would send the same id and
        # get the same order back
        _log.error("checkout attempt %s not closed after order %s", request_id, hub_order_id, exc_info=True)
    return _shown_result(result, review)


_LINK_KEYS = ("order_url", "payment_url")


def _accepts(text: str) -> bool:
    """Is this message a yes — and nothing that asks or refuses?"""
    from app.agent import policy as _pol
    return _pol.customer_agreed([text], last=1, allow_payment_request=False)


async def _currency_cannot_be_billed(ctx: ToolContext, bill: dict, quoted_total) -> dict:
    """The hub cannot bill this customer in the currency they agreed (its
    rule: Kenya pays in shillings; shillings abroad need a person's reason).
    Nothing is created. The writer is told what to settle first."""
    ccy, country = bill.get("currency"), bill.get("country")
    if bill["refuse"] == "home_country_foreign_currency":
        where = "Kenya" if country else "no country on record"
        return {"error": f"no order was created — they agreed {ccy} {money.num(quoted_total) or quoted_total}, "
                         f"but their record places them in {where}, and the shop bills that in KES.",
                "order_placed": False,
                "next_step": ("If they live outside Kenya, ask which country they are in and save it "
                              "(capture_customer / capture_contact with the location), then call "
                              "create_order again. If they are in Kenya, give the total in KES from "
                              "get_cart, get their yes to THAT figure, then call create_order. Never "
                              "send a link for a currency they did not agree.")}
    told = False
    try:
        told = await _team_note(
            ctx, kind="currency_needs_a_person",
            title="💱 Order abroad in KES — needs your decision",
            text=(f"💱 This customer is recorded in {country} and agreed to pay in KES "
                  f"({money.num(quoted_total) or quoted_total}). The hub bills a customer abroad in KES "
                  "only with a stated reason, so Neema has NOT placed the order. Please place it with "
                  "the reason, or requote them in their own currency."),
            body=f"KES order abroad — {ctx.wa_id}")
    except Exception:
        _log.warning("currency note failed for %s", ctx.wa_id, exc_info=True)
    return {"error": f"no order was created — a customer in {country} paying in KES needs a colleague's "
                     "approval in the shop system.",
            "order_placed": False, "team_told": told,
            "next_step": ("Tell them a colleague will confirm the order and how to pay, here. Do not "
                          "give an order number or a link.")}


def _fmt_money(ccy, amount) -> str:
    return f"{ccy} {money.num(amount) or amount}"


def _shown_result(result: dict, review: dict | None) -> dict:
    """What the model is given. When the hub's order is not what the customer
    accepted, the link is withheld and the model is told exactly what to say
    — until the customer confirms a revised total (an amount), or a colleague
    settles it (a currency the customer did not agree)."""
    rv = review or {}
    if not rv or rv.get("confirmed_at"):
        return result
    out = {k: v for k, v in result.items() if k not in _LINK_KEYS}
    acc, hub = rv.get("accepted") or {}, rv.get("hub") or {}
    out["link_held"] = True
    out.pop("say_total_as", None)
    if rv.get("kind") == "order_lines":
        out["order_lines_unconfirmed"] = True
        out["next_step"] = (
            "The order was recorded, but its lines could not be verified against the confirmed items, "
            "quantities and prices. Give no link or payment instructions. Say a colleague is checking "
            "the order and will confirm here. A yes to the total cannot release this link.")
    elif rv.get("kind") == "amount":
        expected = rv.get("expected", acc.get("total"))
        diff = rv.get("difference") or 0
        order_total, diff_ccy = _fmt_money(hub.get("currency"), hub.get("total")), hub.get("currency")
        out["total_changed"] = {
            "accepted": _fmt_money(acc.get("currency"), expected),
            "order_total": order_total,
            "difference": _fmt_money(diff_ccy, abs(diff)) + (" more" if diff > 0 else " less"),
        }
        out["next_step"] = (
            "The order is recorded, but its total is NOT the one they accepted. Tell them "
            f"plainly: they accepted {out['total_changed']['accepted']}, the order came to "
            f"{out['total_changed']['order_total']} — {out['total_changed']['difference']}. Do not "
            "guess at a reason you were not given. Ask whether they are happy to go ahead at the "
            "revised total. Give NO link and no payment details until they say yes; when they "
            "do, call create_order again (the cart is empty — it releases the link for this "
            "order). If they say no, tell them a colleague will correct it and hand over.")
    else:
        out["total_unconfirmed"] = {
            "accepted": _fmt_money(acc.get("currency"), acc.get("total")),
            "order_recorded_as": (_fmt_money(hub.get("currency"), hub.get("total"))
                                  if hub.get("currency") else "not readable"),
        }
        out["next_step"] = (
            "The order is recorded, but not in the currency they agreed "
            f"({out['total_unconfirmed']['accepted']}). Give the order number; give NO link and "
            "no other figure. Say a colleague is confirming the amount and how to pay in their "
            "currency and will message them here. Stay in the conversation.")
    return out


async def _total_differs(ctx: ToolContext, review: dict, pushed: dict) -> None:
    """Tell the team the hub's order is not what the customer accepted."""
    acc, hub = review.get("accepted") or {}, review.get("hub") or {}
    num = pushed.get("order_number")
    a = _fmt_money(acc.get("currency"), review.get("expected", acc.get("total")))
    h = _fmt_money(hub.get("currency"), hub.get("total")) if hub.get("currency") else "an unreadable total"
    if review.get("kind") == "order_lines":
        text = (f"⚠️ ORDER #{num}: the saved items, quantities or prices could not be verified "
                "against the confirmed quote. The payment link is held. Compare the Hub order "
                "with the conversation before taking payment.")
    elif review.get("kind") == "amount":
        text = (f"⚠️ ORDER #{num}: the customer accepted {a}; the hub's order is {h}. Neema has told "
                "them the two figures and asked them to confirm the revised total — no link goes "
                "out until they do. Please check the order's prices.")
    else:
        text = (f"⚠️ ORDER #{num}: the customer accepted {a}; the hub recorded {h}. Neema has NOT "
                "sent a link. Please confirm the amount and the way to pay in the customer's "
                "currency with them here.")
    try:
        await _team_note(ctx, kind="order_total_differs",
                         title="⚠️ Order total differs from what the customer accepted",
                         text=text, body=f"order #{num} — {ctx.wa_id}")
    except Exception:
        _log.warning("order-total note failed for %s", ctx.wa_id, exc_info=True)


async def _earlier_checkout_unanswered(ctx: ToolContext, old: dict) -> None:
    """An earlier checkout for this customer never got the hub's answer and
    they have since changed the order. It may exist in the hub: say so."""
    lines = ((old.get("request") or {}).get("items") or [])
    items_txt = "; ".join(f"{i.get('name') or 'item'} ×{i.get('qty') or i.get('quantity') or 1}" for i in lines)
    try:
        await _team_note(
            ctx, kind="checkout_unanswered",
            title="⚠️ An earlier order attempt may exist in the hub",
            text=("⚠️ An earlier order attempt for this customer got no answer from the hub, and they "
                  f"have since changed the order. Cart then: {items_txt or 'not recorded'}. Please look "
                  "in the hub's WhatsApp Orders for a pending order from them and cancel it if it is "
                  f"there (request id {old.get('client_request_id')}). Neema is placing the changed "
                  "order now."),
            body=f"earlier checkout unanswered — {ctx.wa_id}")
    except Exception:
        _log.warning("earlier-checkout note failed for %s", ctx.wa_id, exc_info=True)


async def _revised_total_step(ctx: ToolContext) -> dict | None:
    """create_order with an empty cart, while the last order's total differs
    from what the customer accepted and they have not yet confirmed it:
    release the link on their yes, repeat the question otherwise. None when
    no order is waiting on that."""
    if ctx.read_only:
        return None
    try:
        waiting = await _checkout.awaiting_total(ctx.db, ctx.channel, str(ctx.wa_id))
        if waiting is None:
            return None
        review = dict(waiting.get("review") or {})
        if review.get("kind") != "amount":
            result = _shown_result(dict(waiting.get("result") or {}), review)
            result["already_created"] = True
            return result
        hub = review.get("hub") or {}
        shown, words = await _checkout.store().said_after_shown(
            ctx.db, ctx.channel, str(ctx.wa_id), waiting.get("completed_at") or _checkout.now(),
            hub.get("total"), hub.get("currency"))
        if ctx.inbound_ids and words:
            current = await _recent_customer_words(ctx, require_current=True)
            if not current or current[0] != words[0]:
                words = []
    except Exception:
        _log.warning("revised-total check failed for %s", ctx.wa_id, exc_info=True)
        return None
    # THEIR YES MUST BE TO THIS FIGURE (second review, 2026-11-30: a "yes"
    # given to the ORIGINAL price released the link when the customer only
    # asked "why did it change?"). It counts only when the revised total has
    # been shown to them in a message of ours, and their newest message since
    # is a yes — not a question, not a no.
    if not (shown and words and _accepts(words[0])):
        out = _shown_result(dict(waiting.get("result") or {}), review)
        out["already_created"] = True
        if shown and words:
            out["customer_has_not_accepted"] = (
                "Their last message is not a yes to the revised total. Answer what they asked, "
                "state the revised total again, and ask plainly whether to go ahead at it.")
        return out
    review["confirmed_at"] = _checkout.now().isoformat()
    await _checkout.store().save(ctx.db, waiting["id"], review=review)
    try:
        from sqlalchemy.orm.attributes import flag_modified
        row_id = await _checkout.store().order_row_id(ctx.db, waiting.get("hub_order_id"))
        row = await ctx.db.get(OrderEvent, row_id) if row_id else None
        if row is not None:
            st = dict(row.state or {})
            st.pop("link_held", None)
            st["revised_total_confirmed_at"] = review["confirmed_at"]
            row.state = st
            flag_modified(row, "state")
            await ctx.db.commit()
    except Exception:
        _log.warning("order link not released on the record for %s", ctx.wa_id, exc_info=True)
    out = dict(waiting.get("result") or {})
    hub = review.get("hub") or {}
    out["already_created"] = True
    out["revised_total_confirmed"] = True
    out["say_total_as"] = _fmt_money(hub.get("currency"), hub.get("total"))
    out["next_step"] = ("They confirmed the revised total. Give the order number and the order link, "
                        f"and state the total as {out['say_total_as']}.")
    return out


# What the customer hears when an order did not go through: short, warm and
# true — nothing was placed, a person has it, they answer here.
ORDER_FAILED_SAY = ("I'm sorry — I couldn't complete your order from my side just now 🙏 "
                    "One of our team has your order details and will confirm it with you "
                    "right here shortly.")


def _hub_failure(exc: Exception) -> tuple[int | None, str, str, bool]:
    """(http status, coarse kind, short reason, may_exist) for a failed push.
    `may_exist`: the hub may have created the order anyway (it timed out, or
    accepted it and sent back something unreadable) — staff must look before
    placing it by hand. Never carries the token or the URL."""
    import httpx as _httpx
    from app.services.hub_health import kind_of
    if isinstance(exc, _httpx.HTTPStatusError):
        status = exc.response.status_code
        reason = ""
        try:
            body = exc.response.json()
            if isinstance(body, dict):
                if status == 409 and body.get("code") == "POSSIBLE_DUPLICATE_ORDER":
                    return status, "duplicate_order", "a similar order may already exist", True
                reason = str(body.get("message") or body.get("error") or "")
        except Exception:
            reason = ""
        if not reason:
            reason = (exc.response.reason_phrase or "").strip() or "error"
        # a 5xx can come after the hub saved the order; a 4xx is a refusal
        return status, kind_of(status), " ".join(reason.split())[:120], status >= 500
    if isinstance(exc, ValueError) and hasattr(exc, "unmatched"):
        return None, "validation", "no cart line matched a hub product", False
    if isinstance(exc, ValueError):          # the hub answered 2xx with a body we can't read
        return None, "unreadable_reply", "the hub's reply could not be read", True
    if isinstance(exc, (_httpx.ConnectError, _httpx.ConnectTimeout)):
        return None, "network", "the hub could not be reached", False
    if isinstance(exc, _httpx.TimeoutException):
        return None, "timeout", "the hub did not answer in time", True
    if isinstance(exc, _httpx.RequestError):  # the line dropped mid-request
        return None, "network", "the connection to the hub broke", True
    return None, "error", " ".join(str(exc).split())[:120] or type(exc).__name__, False


async def _order_failed(ctx: ToolContext, cart: dict, exc: Exception, *, phone: str,
                        quoted: tuple, notes: str = "", request_id: str | None = None) -> dict:
    """create_order could not place the order. Log it loudly; hand the thread
    to the team the way a held reply is (intercept_mode=human + one
    `draft_ready` ring to every agent); leave a flag with the full cart and the
    error so a colleague can place it by hand; and tell the model, in words it
    cannot misread, that NOTHING was placed. One alert per cart, not per retry."""
    status, kind, reason, may_exist = _hub_failure(exc)
    duplicate = kind == "duplicate_order"
    total, ccy = quoted
    lines = cart.get("items") or []
    items_txt = "; ".join(f"{i.get('name') or i.get('product') or 'item'} ×{i.get('qty') or i.get('quantity') or 1}"
                          for i in lines)
    total_txt = f"{ccy} {money.num(total) or total}"
    why = (f"hub {status} ({reason})" if status else f"{kind} ({reason})")
    _log.error("ORDER NOT PLACED for %s/%s — %s; cart: %s = %s",
               ctx.channel, ctx.wa_id, why, items_txt, total_txt)

    try:
        from app.services import hub_health
        if hub_health.path_broken(status, kind):
            await hub_health.record(ctx.redis, ok=False, http_status=status, kind=kind,
                                    source="order")
    except Exception:
        _log.warning("hub order health not recorded", exc_info=True)

    team_has_it = False
    if not ctx.read_only:
        team_has_it = await _hand_failed_order_to_team(
            ctx, phone=phone, why=why, may_exist=may_exist, lines=lines,
            items_txt=items_txt, total_txt=total_txt, notes=notes, request_id=request_id,
            duplicate=duplicate)

    if duplicate:
        return {
            "error": "POSSIBLE DUPLICATE ORDER — no additional order was created.",
            "order_placed": False,
            "team_has_it": team_has_it,
            "say_to_customer": (
                "We may already have an order with these items. Our team will check "
                "and help you continue with your order."
            ),
            "rule": (
                "Do not call create_order again or promise an order number or payment link. "
                "Have the team verify the existing order under the customer's verified phone. "
                "Create another order only if the customer explicitly confirms they want a separate purchase."
            ),
        }

    return {
        "error": (f"ORDER NOT PLACED — {why}. " + ("The hub did not confirm an order."
                                                    if may_exist else "Nothing was created in the hub.")),
        "order_placed": False,
        "team_has_it": team_has_it,
        "say_to_customer": ORDER_FAILED_SAY,
        "rule": ("The order did NOT go through. Never say it is placed, being placed or that "
                 "you are placing it; never give or promise an order number or a payment "
                 "link. Say, in your own warm words, what say_to_customer says: a colleague "
                 "has their order and will confirm it with them here. Do not call "
                 "create_order again."),
    }


async def _hand_failed_order_to_team(ctx: ToolContext, *, phone: str, why: str, may_exist: bool,
                                     lines: list, items_txt: str, total_txt: str,
                                     notes: str, request_id: str | None = None,
                                     duplicate: bool = False) -> bool:
    """Thread → HUMAN, a flag with the cart and the error, one ring. The ring
    and the flag go out once per cart (a retry of the same cart is quiet);
    without redis, once per thread hand-over. True when the team has it."""
    from sqlalchemy import or_
    from app.models.conversation import Conversation, InterceptMode
    from app.models.intercept import Intercept, InterceptAction
    try:
        conv = (await ctx.db.execute(select(Conversation).where(
            Conversation.channel == ctx.channel,
            or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id),
        ))).scalars().first()
        if conv is None:
            _log.error("ORDER NOT PLACED and no %s conversation for %s — nobody was told",
                       ctx.channel, ctx.wa_id)
            return False
        already_human = conv.intercept_mode == InterceptMode.human
        first = not already_human
        if ctx.redis is not None:
            try:
                key = f"order:failed:{ctx.channel}:{ctx.wa_id}:{_order_fingerprint(phone, lines)}"
                first = bool(await ctx.redis.set(key, "1", nx=True, ex=24 * 3600))
            except Exception:
                _log.warning("order-failure dedupe unavailable — alerting", exc_info=True)
                first = True
        conv.intercept_mode = InterceptMode.human
        if first:
            cart_rows = "\n".join(
                f"  • {i.get('name')} ×{i.get('qty') or 1} @ {i.get('unit_price')}"
                f" (hub #{i.get('hub_product_id')}"
                + (f", SKU {i.get('sku')}" if i.get("sku") else "") + ")"
                for i in lines)
            intro = (
                "POSSIBLE DUPLICATE ORDER — no new order was created. Search all Hub sales by the "
                "verified phone and compare basket, status and payments. Resume the existing order "
                "or get explicit confirmation that the customer wants a separate purchase."
                if duplicate else
                "ORDER NOT PLACED — Neema could not create this order in the hub; the "
                "customer was told a colleague will confirm it here. Please place it by hand."
            )
            note = (intro + f"\n• Error: {why}\n• Customer phone: {phone}\n• Cart (quoted "
                    f"{total_txt}):\n{cart_rows}"
                    + (f"\n• Notes: {notes}" if notes else "")
                    + ("\n• The hub may have created it anyway — check WhatsApp Orders "
                       "before placing it again." if may_exist and not duplicate else "")
                    + (f"\n• Request id {request_id}: placing this same cart again from Neema "
                       "sends the same id, so the hub returns the order it has instead of "
                       "making a second one." if request_id and not duplicate else ""))
            ctx.db.add(Intercept(conversation_id=conv.id, action=InterceptAction.flag, note=note))
        await ctx.db.commit()
        if first and ctx.redis is not None:
            try:
                await ctx.redis.publish("ws:channel:agents:all", json.dumps({
                    "event": "notification", "type": "draft_ready",
                    "title": "🛒 Possible duplicate — check existing order" if duplicate
                             else "🛒 Order failed — place it by hand",
                    "body": f"Order NOT placed: {why}. Cart: {items_txt} = {total_txt}"[:200],
                    "conv_id": str(conv.id), "wa_id": ctx.wa_id,
                }))
            except Exception:
                _log.warning("order-failure ring not sent for %s", ctx.wa_id, exc_info=True)
        return True
    except Exception:
        _log.error("ORDER NOT PLACED and the hand-over failed for %s/%s",
                   ctx.channel, ctx.wa_id, exc_info=True)
        try:
            await ctx.db.rollback()
        except Exception:
            pass
        return False


async def _check_numbered_order(number: str, ctx: ToolContext) -> dict:
    from app.services import inbox_payments, payment_picker

    if ctx.public_comment:
        return {"found": False, "note": "Check private order details in a direct conversation."}
    phone = await payment_picker.verified_thread_phone(ctx.db, ctx.channel, ctx.wa_id)
    if not phone:
        return {"found": False, "note": "The team needs to confirm which phone belongs to this order."}
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(timeout=5) as client:
            match = await inbox_payments.check_exact_order(client, None if ctx.read_only else ctx.redis, phone, number)
    except TimeoutError:
        match = {"state": "unavailable"}
    if match["state"] != "matched":
        return {"found": False, "live": match["state"] != "unavailable",
                "note": "This order number could not be verified for this contact. "
                        "Ask the team to check it before confirming a payment or delivery."}

    evidence = match["evidence"]
    paid = bool(evidence and not evidence.get("review_state"))
    payment_status = match["payment_status"]
    if paid:
        payment_status = "paid"
    elif isinstance(payment_status, str) and payment_status.lower() in {"paid", "settled", "completed"}:
        payment_status = "verification_needed"
    return {"found": True, "order_number": match["reference"], "status": match["status"],
            "payment_status": payment_status, "payment_verified": paid,
            "fulfillment_status": match["fulfillment_status"],
            "total_amount": match["total_amount"], "currency_code": match["currency_code"],
            "payment_url": None}


async def _check_order_status(args: dict, ctx: ToolContext) -> dict:
    from app.services import payment_picker

    if not ctx.read_only and not ctx.public_comment and args.get("payment_report_quotes"):
        from app.services.payment_reports import capture_turn_reports
        await capture_turn_reports(channel=ctx.channel, contact=ctx.wa_id,
                                   inbound_ids=ctx.inbound_ids, quotes=args["payment_report_quotes"],
                                   origin="order_check")

    numbers = payment_picker.order_references(*ctx.customer_words)
    if len(numbers) > 1:
        return {"found": False, "note": "Ask which order number the customer wants checked."}
    reference = next(iter(numbers), None) or payment_picker.reference_key(args.get("order_number"))
    if reference:
        return await _check_numbered_order(reference, ctx)

    # Orders are keyed on the customer's PHONE and stamped with their person — a
    # Messenger/IG buyer's handle is a PSID, so look them up by either, or their
    # own order comes back "not found".
    from sqlalchemy import or_
    phone, _name, person_id = await _order_identity(ctx)
    conds = []
    if person_id is not None:
        conds.append(OrderEvent.person_id == person_id)
    if phone:
        conds.append(OrderEvent.wa_id == phone)
    if not conds:
        return {"found": False}
    row = (await ctx.db.execute(
        select(OrderEvent)
        .where(or_(*conds), OrderEvent.hub_order_id.isnot(None))
        .order_by(OrderEvent.created_at.desc()).limit(1)
    )).scalar_one_or_none()
    if row is None:
        return {"found": False}
    from app.routers.order_link import customer_link
    _held = (row.state or {}).get("link_held") if isinstance(row.state, dict) else None
    out = {"found": True, "order_number": row.hub_order_number,
           "payment_url": (None if _held else (customer_link(row) or None))}
    if _held:
        out["link_held"] = True
        out["link_note"] = ("this order's total is not the one the customer accepted — give no link "
                            "until they confirm the revised total (create_order releases it) or a "
                            "colleague settles it")
    try:
        live = await hub_client.fetch_order_status(row.hub_order_id, ctx.redis)
        if live:
            out.update({k: live.get(k) for k in ("status", "payment_status", "fulfillment_status", "total_amount")})
        else:
            out["live"] = False
    except Exception:
        out["live"] = False
    if out.get("live") is False:
        out["note"] = ("the hub did not answer just now — the order exists; say you will "
                       "confirm its status shortly, never guess it")
    try:
        # when it was delivered, from our own record of the hub's event — the
        # date the 14-day repair window is counted from (decision D5)
        from app.services import repair_window as _rw
        rd = _rw.reading(delivered_at=(row.state or {}).get("delivered_at"),
                         hub_status=row.hub_status, hub_fulfillment=row.hub_fulfillment_status,
                         hub_status_at=row.hub_status_at)
        if rd.get("exact"):
            out["delivered_on"] = rd["delivered_at"].date().isoformat()
            out["days_since_delivery"] = rd["days"]
        if rd["window"] in ("inside", "outside"):
            out["repair_window"] = rd["window"]
    except Exception:
        pass
    return out


async def _save_profile_fields(db, person_id, role: str | None = None,
                               organization: str | None = None, *,
                               by_staff: str | None = None) -> dict | None:
    """Person-scoped role/organization (the human's title + ministry) — stored on
    persons.state['profile'] so it survives channel hops and merges.

    None = leave the field unchanged; an empty/whitespace string CLEARS it (the
    sidebar's way to remove a mis-captured role). Returns the resulting profile
    dict, or None when no person row was available to write to."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.models.person import Person
    if person_id is None or (role is None and organization is None):
        return None
    # The lock lasts until the caller's commit (this doesn't commit itself).
    p = await lock_for_write(db, await db.get(Person, person_id))
    if p is None:
        return None
    from app.services import profile_guard as _guard
    st = dict(p.state or {})
    prof = dict(st.get("profile") or {})
    kept = []
    for key, val, limit in (("role", role, 100), ("organization", organization, 200)):
        if val is None:
            continue
        v = val.strip()
        # WHAT STAFF CONFIRMED STAYS (services/profile_guard): Neema's reading
        # of a chat never replaces a colleague's correction.
        if by_staff is None and _guard.confirmed(key, st) and v != (prof.get(key) or ""):
            kept.append(key)
            continue
        if v:
            prof[key] = v[:limit]
        else:
            prof.pop(key, None)
    st["profile"] = prof
    if by_staff is not None:
        st = _guard.mark(st, {"role": role, "organization": organization}, by_staff)
    p.state = st
    flag_modified(p, "state")
    if kept:
        return {**prof, "kept_as_staff_confirmed": kept}
    return prof


async def _record_stated_name(db, person_id, name: str, *, users=None, fallback_user=None) -> str | None:
    """A name the customer gave for themselves, through services/names: it
    outranks every profile name but never a name staff confirmed, and a
    verse, a church or a handle is not taken as their name. Returns a note
    for the writer when the name was not taken, else None."""
    from app.services import names as _names
    clean = (name or "").strip()
    if not clean:
        return None
    if not _names.is_personal(clean):
        return (f"\"{clean}\" is {_names.KIND_WORDS.get(_names.classify(clean), 'not a personal name')}, "
                f"not recorded as their name.")
    if person_id is None:
        # No person behind the row (should not happen on WhatsApp): the old
        # rule, minus overwriting a confirmed name.
        if fallback_user is not None and not fallback_user.name_confirmed:
            fallback_user.name = clean[:100]
            fallback_user.name_confirmed = True
        return None
    from app.models.person import Person as _Person
    person = await db.get(_Person, person_id)
    if users is None:
        users = list(await users_for_person(db, person_id) or [])
    if fallback_user is not None and all(u is not fallback_user for u in users):
        users = [fallback_user] + users           # the row this turn holds is mirrored too
    await _names.record(db, person, clean, by="stated", users=users)
    d = _names.decide(person.state if person is not None else None)
    if d and d.get("by") == "operator" and d.get("value") != clean:
        return f"Staff confirmed their name as \"{d['value']}\"; kept."
    return None


async def _capture_customer(args: dict, ctx: ToolContext) -> dict:
    user = (await ctx.db.execute(select(User).where(User.wa_id == ctx.wa_id))).scalar_one_or_none()
    if user is None:
        return {"ok": False}
    name_note = None
    if args.get("name"):
        name_note = await _record_stated_name(ctx.db, user.person_id, args["name"], users=None,
                                              fallback_user=user)
    change = None
    location_note = None
    from app.services import profile_guard as _guard
    person = None
    if args.get("location") and user.person_id is not None:
        from app.models.person import Person
        person = await lock_for_write(ctx.db, await ctx.db.get(Person, user.person_id))
    if args.get("location") and _guard.confirmed("location", getattr(user, "state", None), person.state if person else None) \
            and args["location"].strip() != (user.location or ""):
        # a colleague confirmed where they are: what the chat suggests is not
        # written over it
        location_note = f"Staff confirmed their location as \"{user.location or ''}\"; kept."
    elif args.get("location"):
        user.location = args["location"].strip()
        # Where they said they are goes on the person WITH its provenance
        # (services/geography: probable country, high confidence; the city
        # when they named one). Their own words outrank the number: a +973
        # customer who says "Nairobi" is placed in Kenya — and this very turn
        # switches to the Kenyan market, as capture_contact already did for
        # Messenger, so the quote and the next turn agree.
        from app.services import geography as _geo
        if person is not None:
            state = dict(person.state or {})
            state["location"] = user.location[:200]
            state["contact_details"] = {**(state.get("contact_details") or {}), "location": state["location"]}
            person.state = state
            change = await _geo.place(ctx.db, person, _geo.stated_readings(user.location), user=user)
    prof = await _save_profile_fields(ctx.db, user.person_id,
                                      args.get("role"), args.get("organization"))
    from app.services import hub_contacts
    await hub_contacts.capture_from_agent(ctx.db, user.person_id, channel=ctx.channel, stated_name=args.get("name") or "",
                               words=ctx.customer_words, public=ctx.public_comment)
    await ctx.db.commit()
    out = {"ok": True, "name": user.name, "location": user.location}
    if name_note:
        out["name_note"] = name_note
    if location_note:
        out["location_note"] = location_note
    if prof:
        out["profile"] = prof
    if change:
        from app.core.countries import market_currency as _mc
        out["placed"] = change["after"].get("country")
        await _geo.note(ctx.db, channel=ctx.channel, contact=ctx.wa_id, change=change)
        # The DECISION's money, not the words' alone: an operator-confirmed
        # residence outranks what they just said, and the turn follows it.
        _decided = _mc(change["after"].get("country_iso"))
        if change["after"].get("country_iso") and _decided != ctx.currency:
            ctx.currency = _decided
            out["currency_now"] = _decided
            out["note"] = (f"Customer is in {change['after'].get('country')} — re-run "
                           f"search_catalog and quote the real {_decided} catalogue prices; "
                           f"do NOT convert.")
    return out


async def _whatsapp_region(ctx: ToolContext, person_id) -> str | None:
    """The country of the customer's own WhatsApp number — this chat's handle on
    WhatsApp, else a WhatsApp identity linked to their person — for reading a
    LOCAL number they share. None when they have no WhatsApp number."""
    from app.core.phone import is_plausible_phone, region_of
    from app.models.person import Identity
    from app.services.identity import whatsapp_handle_proven
    handles = [ctx.wa_id] if ctx.channel == "whatsapp" else []
    handles += (await ctx.db.execute(select(Identity.external_id).where(
        Identity.person_id == person_id, Identity.channel == "whatsapp",
    ).order_by(Identity.created_at))).scalars().all()
    for handle in handles:
        if not is_plausible_phone(handle):
            continue          # a web_ session key rides the whatsapp channel too
        reg = region_of(handle)
        if reg is None and await whatsapp_handle_proven(ctx.db, handle):
            reg = region_of(handle, proven=True)
        if reg:
            return reg
    return None


async def _drop_assumed_readings(db, person_id, e164: str) -> list[str]:
    """Delete this person's phone rows holding the same national digits as
    `e164` under a country code we only ASSUMED (raw.region_assumed — no
    location, no code given, no WhatsApp match). Returns the values dropped.
    Rows without that flag (given with a code, read on evidence, or written
    before 2026-09-05) are left alone."""
    from app.core.phone import national_digits
    from app.models.person import Identifier
    nat = national_digits(e164, proven=True)
    if not nat:
        return []
    rows = (await db.execute(select(Identifier).where(
        Identifier.person_id == person_id, Identifier.type == "phone",
    ))).scalars().all()
    dropped = []
    for row in rows:
        if row.value == e164 or (row.raw or {}).get("region_assumed") is not True:
            continue
        if national_digits(row.value, proven=True) != nat:
            continue
        await db.delete(row)
        dropped.append(row.value)
    if dropped:
        await db.flush()
        _log.info("capture_contact: %s replaces assumed reading(s) %s", e164, dropped)
    return dropped


async def _capture_contact(args: dict, ctx: ToolContext) -> dict:
    """Save stated contact details. An eligible Hub-confirmed purchase can link accounts."""
    from app.services.identity import _select_identity, resolve_or_create_person, WHATSAPP
    from app.services import profile_guard as _guard
    from app.models.person import Person
    name = (args.get("name") or "").strip()
    phone = (args.get("phone") or "").strip()
    location = (args.get("location") or "").strip()

    ident = await _select_identity(ctx.db, ctx.channel, ctx.wa_id)
    if ident is None:
        ident = await resolve_or_create_person(ctx.db, ctx.channel, ctx.wa_id,
                                               source=f"{ctx.channel}_capture")
    out = {"ok": True}
    _change = None
    person = await ctx.db.get(Person, ident.person_id)

    details = {
        field: value[:limit] for field, limit in _guard.CAPTURE_FIELDS.items()
        if isinstance(args.get(field), str) and (value := args[field].strip())
    }
    if "email" in details and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", details["email"]):
        del details["email"]
    if details and person is not None:
        person = await lock_for_write(ctx.db, person)
        state = dict(person.state or {})
        details = {field: value for field, value in details.items() if not _guard.confirmed(field, state)}
        if details:
            state["contact_details"] = {**(state.get("contact_details") or {}), **details}
            if "delivery_location" in details:
                state["delivery_location"] = details["delivery_location"]
            person.state = state
            out.update(details)

    prof = await _save_profile_fields(ctx.db, ident.person_id,
                                      args.get("role"), args.get("organization"))
    if prof:
        out["profile"] = prof

    if name:
        # services/names decides: what they said outranks every profile name
        # (a fuller profile name for the same person still wins — "Meshack"
        # said, "Meshack Munyao" on the profile), never a staff-confirmed one;
        # the channel's own profile name stays on its identity. Person, user
        # rows and the inbox all end up showing the SAME name.
        _note = await _record_stated_name(ctx.db, ident.person_id, name)
        out["name"] = (person.display_name if person is not None else None) or name[:200]
        if _note:
            out["name_note"] = _note

    if location and person is not None:
        # a colleague's confirmed location is marked on the person (routers/crm)
        person = await lock_for_write(ctx.db, person)
        _pst = getattr(person, "state", None) or {}
        if _guard.confirmed("location", _pst) and location != (_pst.get("location") or ""):
            out["location_note"] = f"Staff confirmed their location as \"{_pst.get('location') or ''}\"; kept."
            location = ""
    if location and person is not None:
        from sqlalchemy.orm.attributes import flag_modified
        from app.core.countries import iso_from_text as _iso_txt, name_for_iso, flag_url_for
        state = dict(person.state or {})
        state["location"] = location[:200]
        state["contact_details"] = {**(state.get("contact_details") or {}), "location": state["location"]}
        loc_iso = _iso_txt(location)
        if loc_iso:
            # Country derived from what THEY said — fills the profile (a later
            # shared phone prefix, a stronger signal, may overwrite it).
            state["country_iso"] = loc_iso
            state["country"] = name_for_iso(loc_iso)
            state["flag_url"] = flag_url_for(loc_iso)
            _shims = await users_for_person(ctx.db, ident.person_id)
            _shim = _shims[0] if _shims else None
            if _shim is not None and not _shim.country_iso:
                _shim.country_iso = loc_iso
                _shim.country = state["country"]
                _shim.flag_url = state["flag_url"]
            out["country"] = state["country"]
        else:
            _shim = None
        person.state = state
        flag_modified(person, "state")
        out["location"] = location
        # The same words, recorded WITH their provenance (services/geography):
        # the probable country at high confidence, the city when named. The
        # market decision and the profile read this record first; the user
        # row (when one exists) follows the decision.
        from app.services import geography as _geo
        _change = await _geo.place(ctx.db, person, _geo.stated_readings(location), user=_shim)
        if _change:
            out["placed"] = _change["after"].get("country")
        # "Kenya money" case: the moment their location resolves to Kenya, this
        # very turn switches to the Kenyan market — the next search_catalog call
        # returns real KES catalogue prices (never a USD conversion).
        # Zambia the same way: their own words outrank a number's prefix (a
        # South African number living in Lusaka is quoted in Kwacha).
        from app.core.countries import iso_from_text, market_currency
        _said = market_currency(iso_from_text(location))
        if _said in ("KES", "ZMW") and ctx.currency != _said:
            ctx.currency = _said
            out["currency_now"] = _said
            _where = "Kenya" if _said == "KES" else "Zambia"
            out["note"] = (f"Customer is in {_where} — re-run search_catalog and quote "
                           f"the real {_said} catalogue prices; do NOT convert from USD.")

    if phone:
        from app.core.countries import iso_from_text
        from app.core.phone import whatsapp_ids
        from app.services.identity import to_e164_with_proof
        from app.services.reconcile import attach_identifier
        # A number shared without a country code ("0799223329") must be resolved
        # against THEIR country, not Kenya's — we know it from their captured
        # location (this turn's or the profile's), or else from their own
        # WhatsApp number (this chat's, or one linked to them). Kenya only when
        # nothing places them, and then it is recorded as assumed.
        _users = await users_for_person(ctx.db, ident.person_id)
        _user = _users[0] if _users else None
        region_from_words = (iso_from_text(location)
                             or iso_from_text((person.state or {}).get("location") if person else None)
                             or iso_from_text(_user.location if _user else None))   # panel-edited location
        from app.services.reported_contact import country_evidence
        region_from_words = country_evidence(person.state if person else None) or region_from_words
        region_from_wa = await _whatsapp_region(ctx, ident.person_id)
        region = region_from_words or region_from_wa or "KE"
        e164 = await to_e164_with_proof(ctx.db, phone, region)
        if e164:
            from app.core.phone import carries_country_code
            # Link to the WhatsApp person for that number, if one exists — keep the
            # phone-anchored WhatsApp person as primary (it can transact + be paid).
            # An older Mexican/Brazilian account is keyed in WhatsApp's legacy form.
            wa_ident = None
            for wa_key in whatsapp_ids(e164):
                wa_ident = await _select_identity(ctx.db, WHATSAPP, wa_key)
                if wa_ident is not None:
                    break
            # Is the country EVIDENCE or a parsing default? They gave it
            # ("+254…"/"254…"), or the number was read against a location they
            # stated, or a real WhatsApp contact exists on exactly that number
            # — any of these places them. A bare "0712…" with none of them was
            # assumed Kenyan so the digits could be stored at all: it is
            # recorded as assumed, and it never stamps a country (owner,
            # 2026-09-05: no evidence, no KES).
            assumed = (not carries_country_code(phone, e164) and not region_from_words
                       and not region_from_wa and wa_ident is None)
            # One number, one row. attach_identifier is idempotent on the VALUE,
            # so "0724…" read as Kenyan before their location was known and as
            # South African after it was stored twice — one person holding one
            # number under two country codes (2026-09-21: 11 people). A reading
            # made on evidence replaces the one we only assumed.
            superseded = ([] if assumed
                          else await _drop_assumed_readings(ctx.db, ident.person_id, e164))
            raw = {"as_given": phone[:40], "region_assumed": assumed}
            if superseded:
                raw["supersedes"] = superseded
            other_whatsapp = wa_ident is not None and wa_ident.person_id != ident.person_id
            phone_record = None if other_whatsapp else await attach_identifier(
                ctx.db, ident.person_id, "phone", e164, source=f"{ctx.channel}_capture",
                confidence="self_reported", raw=raw)
            other_holder = getattr(phone_record, "person_id", ident.person_id) != ident.person_id
            if (phone_record is not None and not other_holder and not assumed
                    and getattr(phone_record, "confidence", None) == "self_reported"
                    and (getattr(phone_record, "raw", None) or {}).get("region_assumed")):
                # The same canonical value may already exist from an earlier
                # guessed region. Preserve its prior evidence and clear the
                # assumption now that the customer has supplied country evidence.
                previous = dict(phone_record.raw)
                phone_record.raw = {**previous, **raw, "previous_assumption": previous.get("as_given")}
            if other_holder or other_whatsapp:
                if person is not None:
                    from sqlalchemy.orm.attributes import flag_modified
                    person = await lock_for_write(ctx.db, person)
                    person.state = {**(person.state or {}), "unverified_whatsapp": e164}
                    flag_modified(person, "state")
                out.update({"phone": e164, "phone_verified": False,
                            "phone_note": "Saved for verification. Continue on this channel until verified."})
                from app.services import hub_contacts
                await hub_contacts.capture_from_agent(ctx.db, ident.person_id, channel=ctx.channel, stated_name=name,
                                           words=ctx.customer_words, public=ctx.public_comment)
                await ctx.db.commit()
                if _change:
                    from app.services import geography as _geo
                    await _geo.note(ctx.db, channel=ctx.channel, contact=ctx.wa_id, change=_change)
                return out
            # Keep the stated number available for this conversation's checkout.
            # The identifier's confidence remains self-reported.
            _users2 = await users_for_person(ctx.db, ident.person_id)
            user = _users2[0] if _users2 else None
            if user is not None and (not user.phone or user.phone in superseded):
                user.phone = e164
            # The dialing prefix is the strongest country signal — set the
            # profile's country from it (overwrites a location-derived guess).
            # Never from a prefix we only assumed.
            loc = resolve_country(e164) if not assumed else {}
            if assumed:
                out["country_assumed"] = True
            if loc.get("country_iso"):
                if person is not None:
                    from sqlalchemy.orm.attributes import flag_modified as _fm
                    person = await lock_for_write(ctx.db, person)
                    st = dict(person.state or {})
                    st.update({"country_iso": loc["country_iso"],
                               "country": loc["country"], "flag_url": loc["flag_url"]})
                    person.state = st
                    _fm(person, "state")
                if user is not None:
                    user.country_iso = loc["country_iso"]
                    user.country = loc["country"]
                    user.flag_url = loc["flag_url"]
                out["country"] = loc["country"]
                # …and on the geography record as the TELEPHONE country, with
                # its provenance. The decision (services/geography) still
                # prefers what they said; the user row follows the decision.
                from app.services import geography as _geo
                _tel = _geo.telephone_country(e164)
                if _tel and person is not None:
                    _c2 = await _geo.place(ctx.db, person, [("telephone_country", _tel["iso"],
                                                             {"by": "phone", "confidence": "confirmed",
                                                              "detail": (f"+{_tel['code']}" if _tel.get("code") else None)})],
                                           user=user)
                    _change = _change or _c2
            out["phone"] = e164
            out["phone_verified"] = (wa_ident is not None and wa_ident.person_id == ident.person_id
                                     or getattr(phone_record, "confidence", None) == "deterministic")

    from app.services import hub_contacts
    await hub_contacts.capture_from_agent(ctx.db, ident.person_id, channel=ctx.channel, stated_name=name,
                               words=ctx.customer_words, public=ctx.public_comment)
    await ctx.db.commit()
    if _change:
        from app.services import geography as _geo
        await _geo.note(ctx.db, channel=ctx.channel, contact=ctx.wa_id, change=_change)
    return out


async def _remember(args: dict, ctx: ToolContext) -> dict:
    fact = (args.get("fact") or "").strip()
    if not fact:
        return {"error": "fact is required"}
    # NEVER A PRICE IN MEMORY (audit, 2026-11-05): a remembered "quoted KES
    # 60,500" would come back on every turn for years and beat the live hub
    # row. Sizes, church, role, preferences — yes; money — the hub's.
    from app.agent.review import money_figures
    if money_figures(fact):
        return {"ok": False, "not_saved": "a price is the hub's to remember, not memory's — "
                                          "save the preference or size without the figure"}
    facts = await memorymod.add_fact(ctx.db, ctx.wa_id, fact, channel=ctx.channel)
    return {"ok": True, "memory": facts}


_SOURCE_ALIASES = {
    "fb": "facebook", "meta": "facebook", "ig": "instagram", "insta": "instagram",
    "tik tok": "tiktok", "tik-tok": "tiktok", "wa": "whatsapp", "friend": "referral",
    "referred": "referral", "walk in": "walk_in", "walkin": "walk_in", "web": "website",
    "yt": "youtube",
}


def _norm_source(s: str) -> str:
    s = (s or "").strip().lower()
    return _SOURCE_ALIASES.get(s, s.replace(" ", "_")) or "other"


async def _set_lead_source(args: dict, ctx: ToolContext) -> dict:
    from sqlalchemy.orm.attributes import flag_modified
    source = _norm_source(args.get("source", ""))
    user = await lock_for_write(ctx.db, (await ctx.db.execute(
        select(User).where(User.wa_id == ctx.wa_id))).scalar_one_or_none())
    if user is None:
        return {"ok": False}
    state = dict(user.state or {})
    # FIRST TOUCH STANDS. A webhook-captured ad origin ("facebook_ad") is ground
    # truth — the customer later SAYING "I saw you on Facebook" must not
    # downgrade it. Only an empty origin is filled here; operators can correct
    # via the CRM panel.
    existing = state.get("lead_source")
    if existing:
        await ctx.db.commit()       # lets go of the row: the turn returns to the model
        return {"ok": True, "lead_source": existing,
                "note": "origin already recorded — kept the first touch"}
    state["lead_source"] = source
    user.state = state
    flag_modified(user, "state")
    await ctx.db.commit()
    return {"ok": True, "lead_source": source}


async def _add_tags(args: dict, ctx: ToolContext) -> dict:
    from sqlalchemy.orm.attributes import flag_modified
    new_tags = [str(t).strip() for t in (args.get("tags") or []) if str(t).strip()][:10]
    if not new_tags:
        return {"error": "tags is required"}
    user = await lock_for_write(ctx.db, (await ctx.db.execute(
        select(User).where(User.wa_id == ctx.wa_id))).scalar_one_or_none())
    if user is None:
        return {"ok": False}
    state = dict(user.state or {})
    tags = list(state.get("tags") or [])
    lower = {t.strip().lower() for t in tags}
    for t in new_tags:
        if t.lower() not in lower:
            tags.append(t)
            lower.add(t.lower())
    state["tags"] = tags[:30]
    user.state = state
    flag_modified(user, "state")
    await ctx.db.commit()
    return {"ok": True, "tags": state["tags"]}


async def _team_note(ctx: ToolContext, *, kind: str, title: str, text: str, body: str) -> bool:
    """Tell the team something about this thread WITHOUT muting Neema: a note in
    the conversation (visible in the inbox) and the dashboard ping — the same
    shape check_availability and raise_complaint use. Best-effort."""
    try:
        from sqlalchemy import or_
        from app.models.conversation import Conversation
        from app.models.message import Message, MsgDirection, MsgSender
        conv = (await ctx.db.execute(select(Conversation).where(
            Conversation.channel == ctx.channel,
            or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id),
        ))).scalars().first()
        if conv is None:
            return False
        ctx.db.add(Message(
            channel=conv.channel, wa_id=conv.wa_id,
            external_id=getattr(conv, "external_id", None),
            person_id=conv.person_id, conversation_id=conv.id,
            direction=MsgDirection.outbound, sender=MsgSender.human_agent,
            text=text, media_type="note",
        ))
        await ctx.db.commit()
        if ctx.redis is not None:
            try:
                import json as _json
                await ctx.redis.publish("ws:channel:agents:all", _json.dumps({
                    "event": "notification", "type": kind, "title": title,
                    "body": body, "conv_id": str(conv.id),
                }))
            except Exception:
                pass
        return True
    except Exception:
        _log.info("team note (%s) not recorded", kind, exc_info=True)
        return False


async def _check_availability(args: dict, ctx: ToolContext) -> dict:
    """Ask the team to confirm an item — WITHOUT ending the conversation.

    `handoff_to_human` flips the thread to human mode, which stops Neema
    replying at all. For "do you have a metal jug?" that is far too heavy: the
    customer is mid-purchase, and a thread parked in human mode is one nobody
    answers. This records the demand, drops a note in the thread and pings the
    team, while Neema stays on and keeps selling the rest of the table."""
    item = str(ctx.enquiry_subject or args.get("item") or "").strip()
    if not item:
        return {"error": "name the item to confirm"}
    bounded = bool(ctx.enquiry_subject)
    key = " ".join(item.split())[:160].casefold()
    if bounded and key in ctx.availability_checks:
        return ctx.availability_checks[key]
    if bounded and ctx.enquiry_ambiguous:
        return {"ok": False, "item": item, "team_check_recorded": False,
                "clarification_required": True, "ambiguous_matches": True,
                "note": "Several current products match; ask which one the customer means."}
    try:
        if bounded and ctx.enquiry_unresolved:
            stocked = []
        elif bounded:
            rows, _ = _enquiry_candidates(item, await svc.catalog_items(ctx.db, ctx.redis) or [])
            stocked = []
            if len(rows) > 1:
                _enquiry_hold(ctx, [str(product.get("name")) for product in rows[:3]],
                             ambiguous_matches=True)
                return {"ok": False, "item": item, "team_check_recorded": False,
                        "clarification_required": True, "ambiguous_matches": True,
                        "note": "Several current products match; ask which one the customer means."}
            if len(rows) == 1:
                product = rows[0]
                price = _to_display(product.get("price"), ctx, product.get("price_usd"),
                                    prices=product.get("prices"))
                if (not product.get("is_producible") and not product.get("variants")
                        and product.get("product_type") != "variable" and price and float(price) > 0):
                    stocked = rows
        else:
            stocked = _stock_rows_named(item, await svc.catalog_items(ctx.db, ctx.redis))
    except Exception:
        _log.info("availability: catalogue unreadable — asking the team", exc_info=True)
        stocked = []
    unpriced = bool(args.get("_unpriced"))     # internal: update_cart hold
    if unpriced:
        stocked = []        # a near-named catalogue row is NOT this item
    if stocked:
        return {"ok": True, "item": item, "team_asked": False, "availability": "available",
                "rows": [{"name": p.get("name"), "currency": ctx.currency,
                          "price": _to_display(p.get("price"), ctx, p.get("price_usd"),
                                               prices=p.get("prices"))}
                         for p in stocked[:3]],
                "note": "This is a catalogue item and it is AVAILABLE — no team check "
                        "needed, none was raised. Tell them plainly it's available and "
                        "take the order now; never say you are confirming or checking "
                        "with the team."}
    if ctx.read_only:
        return {"ok": True, "item": item}

    from sqlalchemy import or_
    from app.models.conversation import Conversation, InterceptMode
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import demand, deals

    if bounded:
        ctx.enquiry_unresolved = True
        if ctx.outbox is not None:
            ctx.outbox[:] = [entry for entry in ctx.outbox if entry.get("kind") != "cards"]

    query = select(Conversation).where(
        Conversation.channel == ctx.channel,
        or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id),
    )
    if bounded:
        query = query.with_for_update(key_share=True).execution_options(populate_existing=True)
    try:
        conv = (await ctx.db.execute(query)).scalars().first()
        existing = (deals.team_check_open(await deals.open_deal_for(ctx.db, conversation_id=conv.id))
                    if bounded and conv is not None and conv.intercept_mode == InterceptMode.ai
                    else None)
    except Exception:
        if not bounded:
            raise
        _log.info("bounded availability: could not inspect pending state", exc_info=True)
        await ctx.db.rollback()
        result = {"ok": False, "item": item, "team_check_open": False,
                  "team_check_recorded": False,
                  "note": "Current staff-check state could not be verified."}
        ctx.availability_checks[key] = result
        return result
    if bounded and (conv is None or conv.intercept_mode != InterceptMode.ai):
        await ctx.db.rollback()
        result = {"ok": False, "item": item, "team_check_open": False,
                  "team_check_recorded": False,
                  "note": "The conversation is unavailable or handled by a colleague. "
                          "No automated staff check was recorded."}
        ctx.availability_checks[key] = result
        return result
    if bounded:
        if existing and " ".join(existing.split()).casefold() == key:
            result = {"ok": True, "item": item, "team_check_open": True,
                      "team_check_recorded": True, "already_open": True,
                      "note": "Staff confirmation is already pending for the exact request. "
                              "Acknowledge the pending check without quoting or suggesting substitutes."}
            ctx.availability_checks[key] = result
            await ctx.db.commit()   # release the conversation lock
            return result
        if existing:
            # The existing deal supports one pending item. Keep the earlier
            # commitment; don't falsely represent this new item as recorded.
            result = {"ok": False, "item": item, "team_check_open": False,
                      "team_check_recorded": False,
                      "note": "Another staff confirmation is pending. This distinct request "
                              "has not been recorded as the open check."}
            ctx.availability_checks[key] = result
            await ctx.db.commit()   # release the conversation lock
            return result
    try:
        _pid = await _person_id_of(ctx)
    except Exception:
        _pid = None
    if not bounded:
        await demand.record(ctx.db, item, kind="availability_check",
                            channel=_channel_label(ctx), wa_id=ctx.wa_id, person_id=_pid)
    recorded = False
    if conv is not None:
        ctx.db.add(Message(
            channel=conv.channel, wa_id=conv.wa_id,
            external_id=getattr(conv, "external_id", None),
            person_id=conv.person_id, conversation_id=conv.id,
            direction=MsgDirection.outbound, sender=MsgSender.human_agent,
            text=((f"💰 PRICE NEEDED — the customer wants: {item}\n"
                   "It has no price in the hub, so Neema has NOT quoted it and has not "
                   "put another product in its place. Please price it and reply here.")
                  if unpriced else
                  (f"🔎 AVAILABILITY CHECK — the customer asked for: {item}\n"
                   "Customer acknowledgment is required. Verify delivery in the conversation "
                   "before assuming the customer has been informed. Please confirm and reply here.")),
            media_type="note",
        ))
        if not bounded:
            await ctx.db.commit()  # preserve the established note-first flow
        # The open check is STATE, not just a note (audit F, 2026-11-05): the
        # scheduler holds sales follow-ups while it is open, and the next turn
        # is told not to close on this item until the team's word is in.
        try:
            await deals.open_team_check(ctx.db, conv, item)
            recorded = True   # the service commits the team-check state and pending note
        except Exception as exc:
            _log.info("team check not recorded for %s: %s", ctx.wa_id, exc)
            if bounded:
                await ctx.db.rollback()
        if recorded and bounded:
            # The lock covers the note and open-check commit. A duplicate turn
            # sees that check before logging new demand.
            await demand.record(ctx.db, item, kind="availability_check",
                                channel=_channel_label(ctx), wa_id=ctx.wa_id, person_id=_pid)
        if ctx.redis is not None and (recorded or not bounded):
            try:
                import json as _json
                await ctx.redis.publish("ws:channel:agents:all", _json.dumps({
                    "event": "notification", "type": "availability_check",
                    "title": "🔎 Confirm availability",
                    "body": f"{item} — asked by {conv.wa_id or conv.external_id}",
                    "conv_id": str(conv.id),
                }))
            except Exception:
                pass

    if not recorded:
        result = {"ok": not bounded, "item": item, "team_check_open": False,
                  "team_check_recorded": False,
                  "note": "Staff confirmation could not be recorded. Acknowledge that the "
                          "details are unverified; never that we don't have it or that the "
                          "team has already been asked."}
        if bounded:
            ctx.availability_checks[key] = result
        return result
    result = {"ok": True, "item": item, "team_check_open": True,
              "team_check_recorded": True, "already_open": False,
            "note": "The team has been asked to confirm. Tell them you're checking and "
                    "will come back shortly — never that we don't have it, and not that we "
                    "do either (no 'yes, we sell / have it' until the team answers). Until the "
                    "team's answer is in this chat, do NOT ask them to start, confirm or "
                    "pay for THIS item (no 'shall I start the order?' for it); "
                    + ("acknowledge their requested item without claiming a price or offering substitutes."
                       if bounded else "serve the rest of their list meanwhile — and in the "
                                       "SAME message show the closest items from the same family.")}
    if bounded:
        ctx.availability_checks[key] = result
    return result


async def _handoff_to_human(args: dict, ctx: ToolContext) -> dict:
    """Route this conversation to a person. Channel-aware: a Meta contact's handle
    is a page-scoped PSID, so we match on (channel, external_id) — never mint a
    Conversation with a PSID in wa_id, which is how phantom contacts were born."""
    from sqlalchemy import or_
    from app.models.conversation import Conversation, InterceptMode
    # An escalation usually means "they want something we don't carry" — capture it
    # as demand before routing, so the reason becomes stock/production evidence.
    reason = str(args.get("reason") or "")
    if reason and not ctx.read_only:
        from app.services import demand
        try:
            _pid = await _person_id_of(ctx)
        except Exception:
            _pid = None
        await demand.record(ctx.db, reason, kind="out_of_catalogue",
                            channel=_channel_label(ctx), wa_id=ctx.wa_id, person_id=_pid)
    conv = (await ctx.db.execute(select(Conversation).where(
        Conversation.channel == ctx.channel,
        or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id),
    ))).scalars().first()
    if conv is None and ctx.channel == "whatsapp":
        conv = Conversation(wa_id=ctx.wa_id, channel="whatsapp", external_id=ctx.wa_id)
        ctx.db.add(conv)
    if conv is None:                      # Meta thread we can't find — never invent one
        _log.warning("handoff: no %s conversation for %s", ctx.channel, ctx.wa_id)
        return {"ok": False, "reason": args.get("reason"),
                "note": "conversation not found — tell the customer a colleague will follow up"}
    conv.intercept_mode = InterceptMode.human
    await ctx.db.commit()
    # Three other hand-over paths flag and ring the team; this one set the
    # mode and fell silent (W9, 2026-11-06). Best-effort, never on a draft.
    told = False
    if not ctx.read_only:
        try:
            told = await _team_note(
                ctx, kind="handoff",
                title="🙋 Neema handed a chat to the team",
                text=("🙋 HANDED TO THE TEAM — " + (reason or "the customer needs a person")
                      + ". Neema has stepped back; the next reply here is yours."),
                body=f"{_channel_label(ctx)} {ctx.wa_id} — {reason or 'handoff'}")
        except Exception as exc:
            _log.warning("handoff ring failed for %s: %s", ctx.wa_id, exc)
    return {"ok": True, "reason": args.get("reason"), "team_told": told}


async def _raise_complaint(args: dict, ctx: ToolContext) -> dict:
    """File a complaint as a complete case for the team — WITHOUT muting Neema.

    This is deliberately not `handoff_to_human`. That sets intercept_mode=human,
    which stops the agent replying at all AND drops the thread out of the
    missed-reply sweeper (it only picks up intercept_mode=ai) — so a complaint at
    11pm got one apology and then silence until someone opened the dashboard. The
    angriest customer received the least service.

    Here the conversation stays in AI mode: the team is flagged in the Activity
    log with Neema's findings, a colleague takes it over and has the final word,
    and meanwhile the customer still gets factual answers instead of nothing."""
    from sqlalchemy import or_
    from app.models.conversation import Conversation
    from app.models.intercept import Intercept, InterceptAction

    issue = (args.get("issue") or "").strip()
    if not issue:
        return {"error": "issue is required — describe what the customer says went wrong"}
    findings = (args.get("findings") or "").strip()
    wanted = (args.get("wanted") or "").strip()
    severity = (args.get("severity") or "normal").strip().lower()
    if severity not in ("low", "normal", "high"):
        severity = "normal"

    lines = [f"COMPLAINT ({severity.upper()}) — a colleague must follow up and close this.",
             f"• What the customer says: {issue}"]
    if findings:
        lines.append(f"• What Neema checked/found: {findings}")
    if wanted:
        lines.append(f"• What they're asking for: {wanted}")
    lines.append("• Neema has NOT promised any refund, discount or replacement, and is "
                 "still answering factual questions in the thread until you take over.")
    note = "\n".join(lines)

    conv = (await ctx.db.execute(select(Conversation).where(
        Conversation.channel == ctx.channel,
        or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id),
    ))).scalars().first()
    if conv is None:
        _log.warning("raise_complaint: no %s conversation for %s", ctx.channel, ctx.wa_id)
        return {"ok": False, "logged": False,
                "next_step": "Tell the customer plainly that a colleague will follow up, "
                             "and keep helping with anything factual you can answer."}

    ctx.db.add(Intercept(conversation_id=conv.id, action=InterceptAction.flag, note=note[:2000]))
    # Deliberately NOT conv.intercept_mode = human — see the docstring.
    await ctx.db.commit()
    # A COMPLAINT RINGS THE TEAM (audit C10; decision D12, 2026-11-20). It
    # wrote one Activity row and told nobody, while the customer was told a
    # colleague was on it. Best-effort; never on a draft.
    told = False
    if not ctx.read_only:
        try:
            told = await _team_note(
                ctx, kind="complaint", title=f"⚠️ Complaint ({severity})",
                text=("⚠️ COMPLAINT — " + issue[:160] + ". Neema keeps answering facts; "
                      "the decision is yours."),
                body=f"{_channel_label(ctx)} {ctx.wa_id} — {issue[:120]}")
        except Exception as exc:
            _log.warning("complaint ring failed for %s: %s", ctx.wa_id, exc)
        # … AND IS A TRACKED CASE (owner's policy 5): the same open team check
        # an availability question gets, so it has an owner, ages, is chased by
        # the commitments sweep and holds sales nudges until a colleague
        # answers. Its own session: the order of this turn's reads is untouched.
        try:
            from app.database import AsyncSessionLocal
            from app.services.deals import open_team_check
            async with AsyncSessionLocal() as _db2:
                _conv2 = await _db2.get(Conversation, conv.id)
                if _conv2 is not None:
                    await open_team_check(_db2, _conv2, "Complaint: " + issue[:120])
        except Exception as exc:
            _log.info("complaint case not opened for %s: %s", ctx.wa_id, exc)
    _log.info("complaint raised on %s/%s (severity=%s)", ctx.channel, ctx.wa_id, severity)
    return {
        "ok": True,
        "logged": True,
        "team_told": told,
        "severity": severity,
        "you_may": "explain what happened, give real order status, correct wrong information, "
                   "re-send a payment link, and say a colleague is picking it up (and by when "
                   "if you know).",
        "you_may_not": "promise or initiate a refund, offer a discount, commit to a remake or "
                       "reshipment, guarantee a delivery date you cannot verify, or accept "
                       "blame in a way that binds the business.",
        "next_step": "Tell the customer, warmly and without excuses, what you found and that a "
                     "colleague is now on it. Then STAY with them: keep answering factual "
                     "questions. Do NOT sell anything in this conversation unless they "
                     "themselves move on to buying.",
    }


async def _resolve_cart_items(product: str, ctx: ToolContext) -> list[dict]:
    """The product the customer agreed to, as a REAL cart line (hub product id,
    variant SKU, hub price) — never free text. Empty when it can't be matched."""
    if not product:
        return []
    try:
        catalog = await svc.catalog_items(ctx.db, ctx.redis)
        line = hub_client.resolve_hub_line({"name": product, "sku": product, "qty": 1}, catalog)
    except Exception:
        return []
    if not line:
        return []
    # An unpriced hub product must not become a 0-shilling cart line — a cart
    # that totals wrong is worse than one that asks. The model gets "not
    # matched", checks availability, and the team confirms the price first.
    if not line.get("unit_price"):
        _log.info("cart: refused unpriced hub product %r", line.get("name"))
        return []
    return [{
        "hub_product_id": line["product_id"],
        "name":           line["name"],
        "sku":            line.get("variant_sku") or line.get("sku") or "",
        "variant_id":     line.get("variant_id"),
        "qty":            line["quantity"],
        "unit_price":     line["unit_price"],
        "made_to_order":  bool(line.get("is_producible")),
    }]


async def verified_cart_items(identity: dict, ctx: ToolContext, *, quantity: int = 1,
                              catalog: list[dict] | None = None) -> list[dict]:
    """Bind a concrete selection to a current Hub line; a navigation link
    alone is not a shopping cart. Variable stock items require a variant.
    """
    if not isinstance(identity, dict) or not (identity.get("hub_product_id") or identity.get("product_id")
                                                or identity.get("slug") or identity.get("sku")):
        return []
    if (identity.get("hub_product_id") and identity.get("product_id")
            and str(identity["hub_product_id"]) != str(identity["product_id"])):
        return []
    try:
        if catalog is None:
            catalog = await svc.catalog_items(ctx.db, ctx.redis)
        row, variant = hub_client.resolve_catalog_identity(
            catalog, product_id=identity.get("hub_product_id") or identity.get("product_id"),
            sku=identity.get("parent_sku") or (identity.get("sku") if not identity.get("variant_id") else None),
            slug=identity.get("slug"), name=identity.get("name"),
            variant_id=identity.get("variant_id"), variant_sku=identity.get("variant_sku") or
            (identity.get("sku") if identity.get("variant_id") else None),
            variant_label=identity.get("variant_label"), require_variant=True,
        )
        if row is None or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity < 1:
            return []
        stock = hub_client.catalog_stock(row, variant)
        if not row.get("is_producible") and stock is not True:
            return []
        selected = variant if variant is not None else row
        available_qty = selected.get("available_qty")
        if not row.get("is_producible") and available_qty is not None and float(available_qty) < quantity:
            return []
        line = hub_client.resolve_hub_line(
            {"hub_product_id": row["hub_product_id"], "variant_id": (variant or {}).get("variant_id"),
             "variant_sku": (variant or {}).get("sku"), "quantity": quantity}, catalog)
    except Exception as exc:
        _log.info("cart: exact current selection unavailable: %s", exc)
        return []
    if not line or not line.get("unit_price"):
        return []
    return [{
        "hub_product_id": line["product_id"], "name": line["name"],
        "sku": line.get("variant_sku") or line.get("sku"),
        "variant_id": line.get("variant_id"), "qty": line["quantity"],
        "unit_price": line["unit_price"], "made_to_order": bool(line.get("is_producible")),
        "price_usd": line.get("unit_price_usd"), "prices": line.get("prices") or {},
    }]


async def _whatsapp_checkout_link(args: dict, ctx: ToolContext) -> dict:
    """A TINY tap-to-order link that opens WhatsApp with the order READY — not
    order details typed into a message.

    The item is resolved to a real CART LINE here (hub product id + variant SKU +
    hub price) and stored with the ref. When the customer lands on WhatsApp, that
    ref rebuilds their cart server-side (reconcile_waref), so Neema confirms and
    pushes a proper order to the hub — no re-parsing text, no lost details.

    Returns our own short URL (…/api/o/{ref}) that 302-redirects to the wa.me
    target; falls back to the raw wa.me link when no public host is configured
    (or redis is down, so nothing is lost)."""
    import secrets
    from urllib.parse import quote
    num = (settings.whatsapp_handoff_number or "").lstrip("+").strip()
    if not num:
        return {"error": "WhatsApp checkout number not configured"}
    product = " ".join((args.get("product") or "").split())
    hint = product[:80].strip()                  # short opener, never the full breakdown
    ref = secrets.token_hex(3).upper()          # e.g. '9F2A7C'
    body = (f"Hi Bethany House! I'd like to order {hint}. (ref {ref})"
            if hint else f"Hi Bethany House! I'd like to order. (ref {ref})")
    target = f"https://wa.me/{num}?text={quote(body)}"
    # Only a private, previously built cart is evidence of a customer's selection.
    # A public post or arbitrary product-link request is navigation, not a cart.
    items = []
    if not ctx.public_comment:
        cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
        pending = cart.get("items") or []
        if pending:
            catalog = await svc.catalog_items(ctx.db, ctx.redis)
            selected = []
            for raw in pending:
                line = (hub_client.resolve_hub_line(raw, catalog)
                        if raw.get("hub_product_id") else None)
                if line is None:
                    break
                chosen = await verified_cart_items(
                    {"hub_product_id": line["product_id"], "parent_sku": line.get("sku"),
                     "variant_id": line.get("variant_id"), "variant_sku": line.get("variant_sku")},
                    ctx, quantity=line["quantity"], catalog=catalog)
                if not chosen:
                    break
                # A verified private cart may include per-piece tailoring
                # details. Preserve these only on that exact selected line.
                if isinstance(raw.get("units"), list):
                    chosen[0]["units"] = raw["units"]
                selected.extend(chosen)
            else:
                # Every existing line must verify, and a named product must be
                # one of those lines. An unrelated link must never carry a cart.
                wanted = hub_client.resolve_hub_line({"name": product, "sku": product}, catalog) if product else None
                if not product or (wanted and wanted.get("matched_by") != "contains"
                                   and any(str(x["hub_product_id"]) == str(wanted["product_id"])
                                           and x.get("variant_id") == wanted.get("variant_id")
                                           for x in selected)):
                    items = selected
    scope = "selected_offer" if items else "product_navigation"
    payload = {"scope": scope, "channel": ctx.channel, "target": target,
               "product": product[:200]}
    if items:
        payload.update(external_id=ctx.wa_id, items=items)
    stored = False
    try:
        if ctx.redis is not None:
            await ctx.redis.set(
                f"waref:{ref}",
                json.dumps(payload),
                ex=14 * 24 * 3600,
            )
            stored = True
    except Exception:
        pass                                     # attribution is best-effort
    base = (settings.media_public_url or "").rstrip("/")
    link = f"{base}/api/o/{ref}" if (base and stored) else target
    return {"link": link, "ref": ref, "cart_prepared": bool(items and stored),
            "note": ("Share this exact short link. The verified customer can continue "
                     "their selected cart on WhatsApp." if items and stored else
                     "Share this link to open WhatsApp and continue discussing the product.")}


def _storefront_base() -> str:
    return (settings.storefront_url or "https://bethanyhouse.co.ke").rstrip("/")


def _product_url(slug: str | None) -> str | None:
    """Public product page on the Bethany House storefront (where items are sold):
    https://bethanyhouse.co.ke/product/<slug>. This is the link Neema shares."""
    return f"{_storefront_base()}/product/{slug}" if slug else None


async def _customer_currency(ctx: ToolContext) -> str:
    """This customer's own currency for the shared catalog — from the SAME
    evidence as every quote (services/market): their phone prefix (WhatsApp),
    the IP-geolocated user row (web), or the social identity's evidence chain
    (Meta / TikTok). USD for anyone we can't place. The catalog shows their
    currency where the hub prices it, else USD."""
    from app.core.countries import currency_for_country
    from app.services.market import customer_market
    iso = None
    try:
        _, _loc = await customer_market(ctx.db, ctx.channel, ctx.wa_id)
        iso = _loc.get("country_iso")
    except Exception:
        pass
    if not iso and ctx.channel == "whatsapp":
        iso = (resolve_country(ctx.wa_id) or {}).get("country_iso")
    if iso:
        return currency_for_country(iso)
    return "KES" if ctx.currency == "KES" else "USD"


async def _share_catalog(args: dict, ctx: ToolContext) -> dict:
    """Return a shareable catalog link — the whole storefront, or a deep link to
    one product when named. The link carries the customer's currency so they see
    prices in their own money (KES / USD / ZMW …). Photos + prices, order in a tap."""
    store = _storefront_base()
    product = (args.get("product") or "").strip()
    if not product:
        return {"link": store,
                "note": "Share this so the customer can browse our products with photos and prices."}

    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    match = _match_product(product, catalog)
    if match:
        return {"link": _product_url(match["slug"]), "product": match.get("name"),
                "note": "Share this so the customer can see this product's photos and price, and order in one tap."}
    could = [p.get("name") for p in _product_candidates(product, catalog)][:6]
    if len(could) > 1:
        return {"link": store, "could_be": could,
                "note": (f"'{product}' could be any of these — call again with the EXACT name of "
                         "the one the customer means (or ask them which), not this general link.")}
    return {"link": store,
            "note": "Couldn't find that exact product — sharing the full catalog instead."}


def _product_candidates(query: str, catalog: list[dict]) -> list[dict]:
    """The linkable rows a product name could mean, by WHOLE words: the rows
    whose name carries the query ("stole" → the three stoles), else the rows
    whose name the query carries ("the Bib for my husband" → Bib), longest
    first. Substring matching once turned "bib" into "Bible" and "stole" into
    whichever stole had the longest name (catalogue audit, 2026-10-21)."""
    from app.services.post_catalog import norm_text, words_in
    ql = norm_text(_canonical(query or "", catalog))
    if not ql:
        return []
    rows = [p for p in catalog if p.get("slug") and p.get("name")]
    carry = [p for p in rows if words_in(ql, p.get("name") or "")]
    if not carry:
        carry = [p for p in rows if len(norm_text(p.get("name") or "")) >= 3
                 and words_in(norm_text(p.get("name") or ""), ql)]
    carry.sort(key=lambda p: -len(p.get("name") or ""))
    return carry


def _match_product(query: str, catalog: list[dict]) -> dict | None:
    """Find the catalogue product for a name/SKU: exact name or SKU first, then
    the ONE row a whole-word match leaves. Several rows a name could mean is
    None — never a guess (the caller says which ones). Only products with a
    storefront `slug` are eligible."""
    from app.services.post_catalog import norm_text
    ql = norm_text(_canonical(query or "", catalog))
    raw = norm_text(query or "")
    if not ql:
        return None
    eligible = [p for p in catalog if p.get("slug")]
    sku_rows = [p for p in eligible if norm_text(p.get("sku") or "") in (ql, raw)]
    if len(sku_rows) == 1:
        return sku_rows[0]
    exact = [p for p in eligible if norm_text(p.get("name") or "") in (ql, raw)]
    if exact:
        return exact[0] if len(exact) == 1 else None
    cands = _product_candidates(query, catalog)
    if len(cands) == 1:
        return cands[0]
    if len(cands) > 1:
        # The query naming the whole of one row (its name read from the query)
        # beats rows that merely contain the query.
        whole = [p for p in cands if norm_text(p.get("name") or "") and
                 norm_text(p.get("name") or "") in ql]
        if len(whole) == 1:
            return whole[0]
    return None


async def _record_shared_media(ctx: "ToolContext", *, media_url: str | None, caption: str,
                               waba_msg_id: str | None = None,
                               provider_id: str | None = None, page_id: str | None = None,
                               carousel_index: int | None = None) -> None:
    """Mirror an image Neema sent to the customer into the dashboard thread, so a
    human following the conversation SEES exactly what was shared (and it lands in
    history). `waba_msg_id` is the sent card's wamid — stored so a customer
    reply-quoting the card ("this one, but in steel") resolves back to this row.
    Best-effort — never breaks the send if this fails."""
    if not media_url and carousel_index is None:
        return
    try:
        from datetime import datetime, timezone
        from sqlalchemy import select
        from app.models.conversation import Conversation
        from app.models.message import Message, MsgDirection, MsgSender

        q = select(Conversation)
        if ctx.channel == "whatsapp":
            q = q.where(Conversation.wa_id == ctx.wa_id)
        else:
            q = q.where(Conversation.channel == ctx.channel,
                        Conversation.external_id == ctx.wa_id)
        conv = (await ctx.db.execute(q)).scalars().first()
        if conv is None:
            return
        meta = None
        waba_msg_id = svc.legacy_provider_message_id(waba_msg_id)
        if ctx.channel in ("messenger", "instagram"):
            provider_id = svc.normalize_provider_message_id(provider_id)
            meta = svc.meta_delivery_metadata(page_id, provider_id)
            if carousel_index is not None:
                meta["carousel_index"] = carousel_index
            # A carousel is ONE provider message. Associate its quote ID once,
            # not with every image (which would ambiguously match replies).
            if provider_id and carousel_index in (None, 0):
                waba_msg_id = svc.legacy_provider_message_id(provider_id)
        ctx.db.add(Message(
            wa_id=conv.wa_id, external_id=conv.external_id, conversation_id=conv.id,
            person_id=conv.person_id, channel=conv.channel or ctx.channel,
            direction=MsgDirection.outbound, sender=MsgSender.ai,
            text=caption or None, media_type="image" if media_url else None, media_url=media_url,
            waba_msg_id=waba_msg_id, raw_meta=meta,
        ))
        conv.last_message_at = datetime.now(timezone.utc)
        conv.last_message_preview = (caption or "📷 Photo")[:100]
        await ctx.db.commit()
        if ctx.redis is not None:
            from app.services.redis import broadcast
            await broadcast(ctx.redis, str(conv.id), {
                "type": "new_message", "conversationId": str(conv.id),
                "waId": conv.wa_id or conv.external_id, "direction": "outbound",
                "sender": "ai", "text": caption or "", "mediaType": "image",
                "mediaUrl": media_url,
            })
    except Exception as exc:
        _log.warning("record shared image failed for %s: %s", ctx.wa_id, exc)


async def _person_id_of(ctx: "ToolContext"):
    """This contact's person_id: WhatsApp → the User row; Meta → the Identity."""
    if ctx.channel == "whatsapp":
        u = (await ctx.db.execute(
            select(User).where(User.wa_id == ctx.wa_id))).scalar_one_or_none()
        return u.person_id if u else None
    from app.models.person import Identity
    ident = (await ctx.db.execute(select(Identity).where(
        Identity.channel == ctx.channel,
        Identity.external_id == ctx.wa_id))).scalar_one_or_none()
    return ident.person_id if ident else None


async def _save_parish(args: dict, ctx: ToolContext) -> dict:
    """Attach this customer to their church — the institutional buyer behind the
    individual contact. Also banked as a memory fact so it survives everywhere."""
    from app.services import parish as parish_svc
    name = str(args.get("name") or "").strip()
    if not name:
        return {"error": "pass the church/parish name"}
    # Bank the fact FIRST, unconditionally — so even a contact with no person yet
    # (a fresh web visitor) keeps the church name in memory. The old order skipped
    # this on the no-person path while telling the model it was "noted in memory".
    try:
        await memorymod.add_fact(ctx.db, ctx.wa_id, f"church: {name}", channel=ctx.channel)
    except Exception:
        pass
    person_id = await _person_id_of(ctx)
    if person_id is None:
        return {"ok": False, "note": "no linked profile yet — the name was noted in memory only"}
    p = await parish_svc.attach_person(ctx.db, person_id, name,
                                       location=(args.get("location") or None))
    if p is None:
        return {"ok": False,
                "note": "not recorded as a parish (unclear name, or they already "
                        "belong to a different one — a colleague can change it)"}
    return {"ok": True, "parish": p.name,
            "note": "Parish on file. Their orders now count toward this church's account."}


async def _church_calendar(args: dict, ctx: ToolContext) -> dict:
    """Where we are in the Church year — the one demand signal this business can
    know in advance. Pure computation, no network."""
    from app.core import liturgical
    s = liturgical.summary()
    return {**s,
            "note": "Colours are what the parish must WEAR that season. A season in "
                    "`order_now` is close enough that made-to-order should be started "
                    "now — mention it naturally if they're already shopping, never as "
                    "a hard sell."}


async def _save_measurements(args: dict, ctx: ToolContext) -> dict:
    """Put the customer's sizes on file, on their PERSON — so the figures they gave
    on Messenger are the figures Neema already knows on WhatsApp next time."""
    from app.agent import measurements as mm
    fields = args.get("measurements")
    if not isinstance(fields, dict) or not fields:
        return {"error": "pass the measurements as label → value, e.g. {\"chest\": \"42in\"}"}
    saved = await mm.save_measurements(ctx.db, ctx.wa_id, fields, ctx.channel, source="chat")
    if not saved:
        return {"ok": False, "note": "couldn't save — no profile for this contact yet"}
    return {"ok": True, "measurements": mm.visible(saved),
            "note": "On file. Don't ask for these again — next time confirm them "
                    "('same measurements as last time?') instead of re-asking."}


def _kind_members(kind: str, catalog: list[dict]) -> list[dict]:
    """Return declared Hub family members or a uniquely named Hub item."""
    from app.core import vernacular
    from app.services.post_catalog import norm_text
    rows = [p for p in catalog if p.get("slug") and p.get("name")]
    for query in (kind, vernacular.to_hub(kind)):
        rng = _range_for(query, catalog)
        if rng:
            return [p for p in _range_members(rng, catalog) if p.get("slug")]
        name = norm_text(_canonical(query or "", catalog))
        matches = [p for p in rows if norm_text(p["name"]) == name]
        if len(matches) == 1:
            return matches
    return []


# Words that make two catalogue names the SAME item in another finish or
# colour: "Golden Communion Tray" and "Silver Communion Tray" are both a
# "communion tray". Sizes and pack counts are not here: those are other items.
_VARIANT_WORDS = frozenset((
    "gold", "golden", "silver", "aluminium", "aluminum", "wooden", "wood", "brass", "bronze",
    "white", "black", "red", "blue", "navy", "purple", "green", "cream", "ivory", "grey", "gray",
    "maroon", "burgundy", "brown", "yellow", "pink", "orange", "violet"))


def _item_words(name) -> tuple[str, str]:
    """(the whole name, the name without its finish or colour), both normalised."""
    words = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower()).split()
    return " ".join(words), " ".join(w for w in words if w not in _VARIANT_WORDS)


def alternative_of(name, chosen: list) -> str | None:
    """The item on the order that `name` is another finish or colour of, or
    None: when it IS an item on the order, or is a different item altogether."""
    whole, base = _item_words(name)
    if not base:
        return None
    theirs = [(c, *_item_words(c)) for c in chosen if c]
    if any(w == whole for _, w, _b in theirs):
        return None
    return next((c for c, _w, b in theirs if b == base), None)


def _guard_mode() -> str:
    m = str(getattr(settings, "chosen_item_guard", "live") or "live").lower()
    return m if m in ("live", "shadow", "off") else "live"


async def _hold_unasked_alternatives(cards: list, args: dict, ctx: ToolContext) -> tuple[list, list]:
    """THE ITEM THEY CHOSE STAYS THEIRS (owner, 2026-12-14). A customer chose
    the gold tray, agreed one, and was then sent the silver tray's photos "in
    the meantime". The instructions already said chosen means chosen; nothing
    checked it where the photos leave. Here: once an item is on the order, the
    same item in another finish or colour goes out only on the customer's own
    words asking for it, quoted and found in the record (the rule a removal
    from the order already follows). Before anything is on the order, and for
    any other product, nothing changes: browsing and comparing stay open.

    Returns (the cards to send, the ones held back as {"asked", "chosen"})."""
    mode = _guard_mode()
    if mode == "off" or not cards:
        return cards, []
    try:
        cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
    except Exception:
        return cards, []
    chosen = [i.get("name") for i in ((cart or {}).get("items") or []) if isinstance(i, dict)]
    pairs = [(c, alternative_of(c.get("name"), chosen)) for c in cards]
    if not any(alt for _, alt in pairs):
        return cards, []
    quote = str(args.get("customer_asked") or "").strip()
    if quote and order_sheet.quote_found(quote, await _said_in_record(ctx)):
        return cards, []
    held = [{"asked": c.get("name"), "chosen": alt} for c, alt in pairs if alt]
    try:
        if ctx.redis is not None:
            day = "cards:alt_held:" + datetime.now(timezone.utc).strftime("%Y%m%d")
            await ctx.redis.incr(day)
            await ctx.redis.expire(day, 8 * 86400)
    except Exception:
        pass
    _log.info("chosen-item guard (%s): %s not sent to %s; on the order: %s", mode,
              [h["asked"] for h in held], ctx.wa_id, sorted({h["chosen"] for h in held}))
    if mode == "shadow":
        return cards, []
    return [c for c, alt in pairs if not alt], held


def _held_note(held: list, quoted: bool) -> dict:
    names = [h["asked"] for h in held]
    theirs = sorted({h["chosen"] for h in held})
    return {
        "not_sent": names,
        "not_sent_why": (
            f"NOT SENT: {', '.join(names)}. The customer chose {', '.join(theirs)} (it is on "
            "their order) and this is the same item in another finish or colour"
            + (" (the words you quoted are not in what they wrote)" if quoted else "") + "."),
        "next_step": (
            f"Stay on {', '.join(theirs)}: answer about it and, if photos are wanted, send ITS "
            "card. Never send or present the other one 'in the meantime'. If the customer asked "
            "to see or compare the other one, call again with `customer_asked` = their exact "
            "words. If you think they may want it, ask them first."),
    }


async def _send_product_cards(args: dict, ctx: ToolContext) -> dict:
    """Show the customer product cards; see `_send_cards` for the sending.
    Anything the chosen-item guard held back is said in the result."""
    held: list = []
    more: dict = {}
    out = await _send_cards(args, ctx, held, more)
    if isinstance(out, dict) and not out.get("error"):
        out.update(more)
    if held and isinstance(out, dict):
        out.update(_held_note(held, bool(str(args.get("customer_asked") or "").strip())))
    return out


async def _send_cards(args: dict, ctx: ToolContext, held: list, more: dict) -> dict:
    """Show the customer product cards (photo + name + price + a View link to the
    product page). On WhatsApp these go out as rich interactive cards immediately;
    on other channels (or if no photo/host is available) the card details are
    returned so the model can share them as a short list of links instead."""
    from app.core.phone import is_plausible_phone

    if ctx.enquiry_subject and ctx.enquiry_unresolved:
        return {"ok": False, "sent_cards": 0,
                "note": "No exact product was verified for this request. No substitute cards were sent."}

    raw = args.get("products")
    if isinstance(raw, str):
        raw = [raw]
    names = [str(n).strip() for n in (raw or []) if str(n).strip()][:6]   # cap to 6 cards
    kind = str(args.get("all_of") or "").strip()
    if not names and not kind:
        return {"error": "no products given — pass the exact product names to show"}

    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    if ctx.enquiry_subject:
        exact, _ = _enquiry_candidates(ctx.enquiry_subject, catalog or [])
        if len(exact) != 1:
            ctx.enquiry_unresolved = True
            return {"ok": False, "sent_cards": 0,
                    "note": "No current exact item was verified. No cards were sent."}
        identity = {str(exact[0].get(field) or "").strip().casefold()
                    for field in ("name", "sku")}
        if kind or not names or any(name.casefold() not in identity for name in names):
            return {"ok": False, "sent_cards": 0,
                    "note": "The requested cards do not match the exact item. No cards were sent."}

    picked: list = []
    if kind:
        # A general question about one kind: every one we have, main photo
        # each, cheapest first; never more than one carousel holds.
        members = _kind_members(kind, catalog)
        if not members and not names:
            return {"error": f"no product of the kind \"{kind}\" was found in the catalogue",
                    "hint": "call search_catalog, then pass the exact product names in `products`"}
        limit = max(1, int(getattr(settings, "product_range_max", 10) or 10))
        if len(members) > limit:
            more["more_of_this_kind"] = len(members) - limit
            more["more_note"] = (
                f"{len(members) - limit} more of this kind were not shown (the dearer ones). "
                "Ask what they are looking for (finish, size, budget) before showing more.")
        picked = members[:limit]
    selected = [(p, None) for p in picked]
    if not selected:
        from app.agent.catalog_projection import exact_selection
        for q in names:
            parent, variant, error = exact_selection(catalog, q)
            if not error:
                selected.append((parent or _match_product(q, catalog), variant))

    cards, seen = [], set()
    for p, variant in selected:
        if not p or not p.get("slug") or p.get("catalogue_stale"):
            continue
        identity = (p.get("slug"), (variant or {}).get("variant_id"))
        if identity in seen:
            continue
        seen.add(identity)
        price = hub_client.catalog_price(variant if variant is not None else p, ctx.currency,
                                         usd_rate=ctx.usd_rate)
        price_text = _fmt_price(price, ctx.currency)
        if variant is None and p.get("variants"):
            prices = [hub_client.catalog_price(v, ctx.currency, usd_rate=ctx.usd_rate)
                      for v in p["variants"]]
            if prices and all(v is not None for v in prices):
                lo, hi = min(prices), max(prices)
                price_text = (_fmt_price(lo, ctx.currency) if lo == hi else
                              "From " + _fmt_price(lo, ctx.currency))
            else:
                price_text = ""
        elif p.get("variants_unavailable"):
            price_text = ""
        # A photo that shows another kind of item (a chasuble on "White
        # Cassock", owner 2026-12-07) is never sent: the next good photo, or none.
        from app.services.catalog_photo_guard import clean_photos
        _card_img, _gallery = await clean_photos(ctx.redis, p)
        if variant is not None:
            # A shared parent gallery may show a sibling finish/size. Do not
            # label it as the exact variant's photo without variant evidence.
            _card_img, _gallery = None, []
        cards.append({
            "name": hub_client._variant_name(p, variant) if variant is not None else p.get("name"),
            "price_text": price_text,
            "image": _card_img,
            "url": _product_url(p.get("slug")),   # Bethany House storefront product page
            "slug": p.get("slug"),
            # The hub gallery (owner's rule, 2026-08-18: "products with
            # several images should share images as a bunch") — ordered,
            # primary first. Only consumed when a single product is shown.
            "gallery": _gallery,
        })

    if cards:
        cards, _held = await _hold_unasked_alternatives(cards, args, ctx)
        held.extend(_held)
        if not cards:
            return {"ok": False, "sent_cards": 0}

    if not cards:
        could = {q: [p.get("name") for p in _product_candidates(q, catalog)][:6] for q in names}
        could = {q: v for q, v in could.items() if len(v) > 1}
        out = {"error": "none of those products were found in the catalogue",
               "hint": "call search_catalog first, then pass the exact product names it returns"}
        if could:
            # A name that fits several rows ("stole") is never sent as a guess.
            out["could_be"] = could
            out["hint"] = ("those names fit several products — pass the EXACT name of the one the "
                           "customer means (could_be), or ask them which")
        return out

    # The album rule: when exactly ONE product is being shown and the hub
    # carries several photos of it, the card is followed by the REST of its
    # gallery as consecutive images — chat apps group those into an album, so
    # the customer sees the garment from every angle the owner photographed.
    # Never for multi-product comparisons (six galleries at once is a flood).
    # At most FOUR photos of the product in all (owner, 2026-12-14: first
    # "maximum 3", then "make it four": the tray covered, half open, with its
    # cups, lid off): the hub's primary, then the next ones in the hub's own
    # order, so the order staff set there chooses the angles.
    _extras: list[str] = []
    if len(cards) == 1 and len(cards[0]["gallery"]) > 1:
        # gallery[0] IS the primary the card already shows (the card uses its
        # thumb variant), so the album starts at the second photo.
        _seen_urls = {cards[0]["image"], cards[0]["gallery"][0]}
        for u in cards[0]["gallery"][1:]:
            if u and u not in _seen_urls:
                _seen_urls.add(u)
                _extras.append(u)
        _extras = _extras[:max(0, int(getattr(settings, "product_photos_max", 4) or 4) - 1)]

    # AFTER THE CHECK (audit H2): in a live turn the cards are queued and go
    # out with the reply once it has passed; a held reply withholds them.
    rich = (ctx.channel == "whatsapp" and is_plausible_phone(ctx.wa_id)) \
        or ctx.channel in ("messenger", "instagram")
    sendable = [c for c in cards if c["image"] or c["url"]]
    if ctx.outbox is not None and rich and sendable:
        slugs = tuple(c["slug"] for c in cards)
        if not any(o.get("key") == slugs for o in ctx.outbox):
            async def _go(_cards=cards, _ex=_extras):
                return await _deliver_cards(_cards, _ex, ctx)
            ctx.outbox.append({"kind": "cards", "key": slugs, "send": _go,
                               "names": [c["name"] for c in cards]})
        album = len(_extras) if len(sendable) == 1 else 0
        return {"ok": True, "queued": True, "queue_key": list(slugs),
                "sent_cards": len(sendable), "album_photos": album,
                "note": "Cards are queued after review. Reply briefly without claiming delivery; "
                        "their actual outcome will be handled before the reply is sent."}
    return await _deliver_cards(cards, _extras, ctx)


def _cards_note(channel: str, album: int) -> str:
    """What the writer is told once cards are on their way."""
    if channel == "whatsapp":
        if album:
            return (f"The card AND {album} more photo(s) of it (other angles from its gallery, "
                    "as an album) were delivered. Reply with only a short line — "
                    "never say you can't send more photos, and do NOT repeat the "
                    "name, price or link as text.")
        return ("Cards with photo, price and a View button were delivered to the "
                "customer. Reply with only a short line (ask which one, or their "
                "size/quantity) — do NOT repeat the names, prices or links as text.")
    if album:
        return (f"The card AND {album} more photo(s) of it (other angles from its "
                "gallery, as an album) were sent. Add only a short line — "
                "never say you can't send more photos.")
    return ("A swipeable carousel of product cards (photo, price, View "
            "button) was sent. Add only a short line — do NOT re-list the "
            "names, prices or links as text.")


async def _deliver_cards(cards: list, _extras: list, ctx: ToolContext) -> dict:
    """Send the prepared cards now. Returns what went (`sent_cards`), or the
    card details as text (`products`) when nothing could be delivered."""
    from app.core.phone import is_plausible_phone

    def text_products(rows):
        return [{"name": c["name"], "price": c["price_text"], "link": c["url"]} for c in rows]
    # Rich WhatsApp cards — only for a real WhatsApp phone (never a Meta PSID or a
    # web session key), and only when we have a storefront URL to link to.
    if ctx.channel == "whatsapp" and is_plausible_phone(ctx.wa_id):
        from app.services.media_convert import to_sendable_image
        sent = 0
        missing = []
        uncertain = []
        for c in cards:
            try:
                # WhatsApp image messages reject .webp — convert the hub photo to jpg.
                img = await to_sendable_image(c["image"])
                if not img and not c["url"]:
                    # Nothing to show and nowhere to send them: let the model
                    # describe it in words rather than send an empty card.
                    _log.info("send_product_cards: %s has no photo and no link",
                              c["slug"])
                    missing.append(c)
                    continue
                if not img:
                    _log.info("send_product_cards: %s has no photo in the "
                              "catalogue — card goes out without one", c["slug"])
                card_wamid = await svc._send_waba_product_card(
                    ctx.wa_id, image_url=img, title=c["name"],
                    body=c["price_text"], url=c["url"])
                sent += 1
                if not card_wamid:
                    uncertain.append(c)
                _log.info("product card sent to %s: %s (img=%s)", ctx.wa_id, c["slug"],
                          "yes" if img else "no")
                # Mirror the photo into the dashboard thread so a human sees it too —
                # with the card's wamid, so a reply-quote of the card resolves to it.
                await _record_shared_media(
                    ctx, media_url=img,
                    caption=" — ".join(x for x in (c["name"], c["price_text"]) if x),
                    waba_msg_id=card_wamid)
            except Exception as exc:
                _log.warning("send_product_cards: card failed for %s: %s", c["slug"], exc)
                if isinstance(exc, (svc.SendOutcomeUnknown, *svc._UNKNOWN_AFTER_WRITE)):
                    uncertain.append(c)
                else:
                    missing.append(c)
        album = 0
        album_uncertain = False
        if sent and _extras:
            # The bunch: consecutive images from the same sender — WhatsApp
            # renders them grouped as an album under the card. Best-effort per
            # photo; a broken image never blocks the rest.
            total = len(_extras) + 1
            for i, u in enumerate(_extras, start=2):
                try:
                    img = await to_sendable_image(u)
                    if not img:
                        continue
                    wamid = await svc._send_waba_image(ctx.wa_id, img)
                    album += 1
                    if not wamid:
                        album_uncertain = True
                    await _record_shared_media(
                        ctx, media_url=img,
                        caption=f"{cards[0]['name']} — photo {i}/{total}",
                        waba_msg_id=wamid)
                except Exception as exc:
                    if isinstance(exc, (svc.SendOutcomeUnknown, *svc._UNKNOWN_AFTER_WRITE)):
                        album_uncertain = True
                    _log.warning("send_product_cards: album photo failed for %s: %s",
                                 cards[0]["slug"], exc)
            if album:
                _log.info("product album sent to %s: %s (+%d photos)",
                          ctx.wa_id, cards[0]["slug"], album)
        if sent or uncertain:
            result = {"ok": True, "sent_cards": sent, "album_photos": album,
                      "delivery": "unknown" if uncertain or album_uncertain else "sent",
                      "note": ("Some delivery outcomes are uncertain; do not claim they were delivered."
                               if uncertain or album_uncertain else _cards_note("whatsapp", album))}
            if missing:
                result["products"] = text_products(missing)
                result["note"] = "Some cards did not go through. Include the fallback product information."
            return result

    # Rich cards on Messenger / Instagram — a NATIVE generic-template carousel
    # (photo + name + price + View button, swipeable), the web-chat card look.
    if ctx.channel in ("messenger", "instagram"):
        from app.services.media_convert import to_sendable_image
        elements = []
        for c in cards:
            el = {
                "title": (c["name"] or "")[:80],
                "subtitle": (c["price_text"] or "")[:80],
            }
            # The View button needs a link, but a card without one still shows
            # the photo and the price — far better than a text-only reply.
            if c["url"]:
                el["default_action"] = {"type": "web_url", "url": c["url"]}
                el["buttons"] = [{"type": "web_url", "url": c["url"], "title": "View"}]
            img = await to_sendable_image(c["image"])
            if img:
                el["image_url"] = img
            c["_img"] = img
            if not img and not c["url"]:
                _log.info("send_product_cards: %s has no photo and no link", c["slug"])
                continue
            elements.append(el)
        if elements:
            try:
                from app.services.meta_send import send_meta_carousel, page_of_contact
                page_id = await page_of_contact(ctx.channel, ctx.wa_id)
                carousel_id = await send_meta_carousel(ctx.wa_id, elements, page_id=page_id)
            except Exception as exc:
                from app.services.messaging import SendOutcomeUnknown
                _log.warning("send_product_cards: meta carousel failed: %s", exc)
                if isinstance(exc, SendOutcomeUnknown):
                    for index, card in enumerate(c for c in cards if c.get("_img") or c.get("url")):
                        await _record_shared_media(
                            ctx, media_url=card.get("_img"),
                            caption=" — ".join(x for x in (card["name"], card["price_text"]) if x),
                            page_id=page_id, carousel_index=index)
                    return {"ok": False, "sent_cards": 0, "delivery": "unknown",
                            "products": text_products([c for c in cards if not (c.get("_img") or c.get("url"))]),
                            "note": "The carousel delivery is uncertain. Do not resend or claim it went through."}
                # Last resort before words: send the photos as plain attachments.
                # A customer asking "how much is the lay reader set?" should SEE
                # the set, even when the rich carousel can't be delivered.
                photos = 0
                photos_uncertain = False
                try:
                    from app.services.meta_send import send_meta_media, page_of_contact
                    page_id = await page_of_contact(ctx.channel, ctx.wa_id)
                    for c in cards:
                        if not c.get("_img"):
                            continue
                        photo_id = await send_meta_media(ctx.wa_id, "image", c["_img"],
                                                         page_id=page_id)
                        if not photo_id:
                            photos_uncertain = True
                        await _record_shared_media(
                            ctx, media_url=c["_img"],
                            caption=" — ".join(x for x in (c["name"], c["price_text"]) if x),
                            provider_id=photo_id, page_id=page_id)
                        photos += 1
                except Exception as exc2:
                    if isinstance(exc2, SendOutcomeUnknown):
                        photos_uncertain = True
                    _log.warning("send_product_cards: photo fallback failed: %s", exc2)
                if photos or photos_uncertain:
                    return {"ok": True, "sent_cards": photos,
                            "delivery": "unknown" if photos_uncertain else "sent",
                            "products": text_products(cards),
                            "note": ("Image delivery is uncertain. Share the factual prices and links without claiming delivery."
                                     if photos_uncertain else "The product photo(s) were sent as images (the rich "
                                     "carousel was unavailable). Add one short line with the "
                                     "price and the link so they can tap through.")}
                # fall through to the text-link list
            else:
                _log.info("product carousel sent to %s (%s cards) on %s",
                          ctx.wa_id, len(elements), ctx.channel)
                # Mirror each photo into the dashboard thread so a human sees them too.
                shown_cards = [c for c in cards if c.get("_img") or c.get("url")]
                for index, c in enumerate(shown_cards):
                    try:
                        await _record_shared_media(
                            ctx, media_url=c.get("_img"),
                            caption=" — ".join(x for x in (c["name"], c["price_text"]) if x),
                            provider_id=carousel_id, page_id=page_id, carousel_index=index)
                    except Exception as exc:
                        _log.warning("accepted Meta carousel could not be mirrored: %s", exc)
                # Single product with a hub gallery → the rest of its photos
                # follow the carousel as an album (same rule as WhatsApp).
                album = 0
                album_uncertain = False
                total = len(_extras) + 1
                for i, u in enumerate(_extras, start=2):
                    try:
                        img = await to_sendable_image(u)
                        if not img:
                            continue
                        from app.services.meta_send import send_meta_media
                        photo_id = await send_meta_media(ctx.wa_id, "image", img, page_id=page_id)
                        album += 1
                        if not photo_id:
                            album_uncertain = True
                        await _record_shared_media(
                            ctx, media_url=img,
                            caption=f"{cards[0]['name']} — photo {i}/{total}",
                            provider_id=photo_id, page_id=page_id)
                    except Exception as exc:
                        if isinstance(exc, svc.SendOutcomeUnknown):
                            album_uncertain = True
                        _log.warning("send_product_cards: meta album photo failed "
                                     "for %s: %s", cards[0]["slug"], exc)
                confirmed = carousel_id and not album_uncertain
                result = {"ok": True, "sent_cards": len(elements), "delivery": "sent" if confirmed else "unknown",
                          "album_photos": album, "note": _cards_note(ctx.channel, album) if confirmed else
                          "The provider accepted the request, but returned no message ID. Do not claim confirmed delivery."}
                missing = [c for c in cards if not (c.get("_img") or c.get("url"))]
                if missing:
                    result["products"] = text_products(missing)
                    result["note"] = "Some products could not be shown in the carousel. Include their fallback details."
                return result

    # Non-WhatsApp channel, or nothing could be sent: hand the details back so the
    # model shares them as a short text list with links.
    return {"ok": True, "sent_cards": 0,
            "products": text_products(cards),
            "note": "The rich card could not be delivered this time — describe each item in "
                    "words (its price, what it comes with) with its link so the customer can "
                    "tap through. NEVER say you can't send photos: you can, and the next "
                    "attempt may well go through."}


async def _pause_blocked(ctx: ToolContext) -> str | None:
    """Why this chat may not be paused: a complaint raised in the last 7 days,
    a team check still open, or items in the cart. Its own session."""
    from datetime import timedelta
    from sqlalchemy import or_
    from app.database import AsyncSessionLocal
    from app.models.conversation import Conversation
    from app.models.intercept import Intercept, InterceptAction
    async with AsyncSessionLocal() as db:
        conv = (await db.execute(select(Conversation).where(
            Conversation.channel == ctx.channel,
            or_(Conversation.external_id == ctx.wa_id, Conversation.wa_id == ctx.wa_id)))).scalars().first()
        if conv is None:
            return None
        since = datetime.now(timezone.utc) - timedelta(days=7)
        n = (await db.execute(select(Intercept.id).where(
            Intercept.conversation_id == conv.id, Intercept.action == InterceptAction.flag,
            Intercept.created_at >= since, Intercept.note.like("COMPLAINT%")).limit(1))).first()
        if n:
            return "this customer has an open complaint"
        try:
            from app.services.deals import open_deal_for, team_check_open
            deal = await open_deal_for(db, conversation_id=conv.id)
            if deal is not None and team_check_open(deal):
                return "the team still owes this customer an answer"
        except Exception:
            pass
        try:
            cart = await cartmod.get_cart(db, ctx.wa_id, ctx.channel)
            if cart.get("items"):
                return "this customer has an order in progress"
        except Exception:
            pass
    return None


async def _pause_conversation(args: dict, ctx: ToolContext) -> dict:
    """Code-enforced cooldown: the reply schedulers skip this contact while the
    key lives, so drift costs zero tokens for 2 hours. Best-effort — no redis,
    no pause (the agent's polite close still went out)."""
    # A COMPLAINT OR AN OPEN ORDER IS NEVER PAUSED (audit H10, 2026-11-23): the
    # pause lifts only on buying words, so a complaint with none got silence.
    try:
        _why = await _pause_blocked(ctx)
    except Exception:
        _why = None
    if _why:
        return {"ok": False, "paused": False, "error": f"not paused — {_why}",
                "next_step": "Keep serving this customer. If they are off-topic, answer in one "
                             "line and return to what they came for."}
    try:
        if ctx.redis is not None:
            await ctx.redis.set(f"agent:pause:{ctx.channel}:{ctx.wa_id}", "1", ex=2 * 3600)
            # Activity log: the pause must be visible to the team, not silent.
            try:
                from sqlalchemy import or_
                from app.models.conversation import Conversation
                from app.models.intercept import Intercept, InterceptAction
                conv = (await ctx.db.execute(select(Conversation).where(
                    Conversation.channel == ctx.channel,
                    or_(Conversation.external_id == ctx.wa_id,
                        Conversation.wa_id == ctx.wa_id)))).scalars().first()
                if conv is not None:
                    ctx.db.add(Intercept(conversation_id=conv.id,
                                         action=InterceptAction.flag,
                                         note="AI paused this conversation for 2 hours "
                                              "(repeated off-topic drift)"))
                    await ctx.db.commit()
            except Exception:
                pass
            return {"ok": True, "paused_hours": 2}
    except Exception as exc:
        _log.warning("pause_conversation failed for %s: %s", ctx.wa_id, exc)
    return {"ok": False}


_SUPPLY_WORDS_RE = re.compile(
    r"\b(?:divai|wine|wafers?|hosts?|bread|cups?|candles?|incense|charcoal|oil|supplies|"
    r"run(?:s|ning)? out|refill|restock|replenish\w*|next (?:round|batch|delivery))\b",
    re.IGNORECASE)
_CHECK_IN_KINDS = {"purchase_decision": "check_in", "delivery": "check_in",
                   "supplies": "replenishment"}
_CHECK_IN_LABEL = {"purchase_decision": "Customer-agreed check-in",
                   "delivery": "Delivery check-in", "supplies": "Supplies check-in"}


def check_in_about(args: dict) -> str:
    """The commitment's purpose — the model's `about` when given, else read
    from the reason (supply words → supplies). Never a guess beyond that."""
    about = str(args.get("about") or "").strip().lower()
    if about in _CHECK_IN_KINDS:
        return about
    if _SUPPLY_WORDS_RE.search(str(args.get("reason") or "")):
        return "supplies"
    return "purchase_decision"


async def _schedule_check_in(args: dict, ctx: ToolContext) -> dict:
    """Book — or move — the ONE check-in this customer has for a purpose.

    Audit, 2026-11-05: every call used to add a new row, the prompt asks for
    the call whenever a day is named, and each turn re-reads the thread, so
    Judas was booked for Thursday twice (and Wednesday besides) and heard from
    us five times. Now the identity of a check-in is (conversation, purpose):
    a second call for the same purpose updates the date and the reason, and
    tells the model it was already booked. Genuinely different commitments
    (a supplies check-in and a purchase decision) stay separate rows.
    process_due sends the message (a template when the window has closed —
    the follow-up template for a decision, never the replenishment one)."""
    from datetime import timedelta
    on_day = (args.get("on_day") or "").strip().lower()
    hour_utc = 7                                   # default 10:00 Nairobi
    if on_day:
        # Server-side calendar maths (owner rule): the named day is computed
        # from TODAY, and a weekday check-in lands that day's EVENING (18:00
        # Nairobi) — after the service/committee the customer was waiting on.
        from app.services.deals import _WEEKDAYS, next_weekday_nbo
        now_nbo = datetime.now(timezone.utc) + timedelta(hours=3)
        if on_day in ("tomorrow", "kesho"):
            days = 1
        elif on_day == "next week":
            days = 7
        else:
            day = on_day.removeprefix("next ").strip()
            if day not in _WEEKDAYS:
                return {"error": "on_day must be a weekday name, 'tomorrow' or 'next week'"}
            days = (next_weekday_nbo(day, now_nbo) - now_nbo).days
            hour_utc = 15                          # 18:00 Nairobi, their day
    else:
        try:
            days = int(args.get("days_from_now") or 0)
        except (TypeError, ValueError):
            return {"error": "days_from_now must be a number of days"}
    days = max(1, min(days, 90))
    reason = (args.get("reason") or "").strip()
    if not reason:
        return {"error": "reason is required — what should the check-in be about?"}
    # A CHECK-IN NEEDS A TIME THE CUSTOMER NAMED (policy ACT-03; decision D8,
    # 2026-11-20). Read from their own recent words. Recorded always; refused
    # only when the policy is enforced.
    try:
        from app.agent import policy as _pol
        if not ctx.read_only and not _pol.customer_named_a_time(await _recent_customer_words(ctx, limit=4)):
            _f = [_pol.finding("ACT-03", "check-in scheduled though the customer named no time")]
            _held = _pol.enforced(_f)
            await _pol.record(ctx.redis, _f, route="schedule_check_in", channel=ctx.channel,
                              key=str(ctx.wa_id or ""))
            if _held:
                return {"error": "no check-in was booked — the customer has not said when to come back to them",
                        "next_step": "Do not promise to check in. If it helps, ask when would suit them; "
                                     "book it only once they name a time."}
    except Exception as _exc:
        _log.info("check-in time check skipped for %s: %s", ctx.wa_id, _exc)
    about = check_in_about(args)
    kind = _CHECK_IN_KINDS[about]
    if ctx.read_only:
        return {"ok": True, "preview": True, "about": about}
    from app.models.agent_action import AgentAction
    from app.models.conversation import Conversation
    channel = _channel_label(ctx)
    where = (Conversation.wa_id == ctx.wa_id) if ctx.channel == "whatsapp" else (
        (Conversation.channel == ctx.channel) & (Conversation.external_id == ctx.wa_id))
    conv = (await ctx.db.execute(select(Conversation).where(where))).scalar_one_or_none()
    if conv is None:
        return {"error": "no conversation found to attach the check-in to"}
    # Count days on the NAIROBI calendar, then convert once — adding Nairobi
    # days to a UTC clock is one day early for anyone writing 00:00–03:00 NBO.
    _nbo_now = datetime.now(timezone.utc) + timedelta(hours=3)
    due = (_nbo_now + timedelta(days=days)).replace(
        hour=hour_utc + 3, minute=0, second=0, microsecond=0) - timedelta(hours=3)
    label = f"{_CHECK_IN_LABEL[about]} ({channel}): {reason[:400]}"
    # The open row for this purpose, if any. Rows booked before purposes
    # existed (kind "replenishment", reason "Customer-agreed check-in …") are
    # purchase-decision check-ins and count as that purpose.
    open_rows = (await ctx.db.execute(select(AgentAction).where(
        AgentAction.conversation_id == conv.id,
        AgentAction.status.in_(("planned", "needs_approval")),
        AgentAction.kind.in_(("check_in", "replenishment")),
    ).order_by(AgentAction.due_at))).scalars().all()

    def _purpose_of(row) -> str:
        r = row.reason or ""
        if row.kind == "replenishment" and not r.startswith("Customer-agreed check-in"):
            return "supplies"
        if r.startswith("Delivery check-in"):
            return "delivery"
        return "purchase_decision"

    existing = next((r for r in open_rows if _purpose_of(r) == about), None)
    if existing is not None:
        was = existing.due_at
        existing.due_at = due
        existing.kind = kind
        existing.reason = label
        existing.status = "planned"
        existing.draft = None
        existing.dedupe_key = f"check_in:{about}"
        existing.source = getattr(existing, "source", None) or "tool"
        await ctx.db.commit()
        moved = was is not None and abs((was - due).total_seconds()) > 3600
        return {"ok": True, "check_in_on": due.strftime("%d %b %Y"), "about": about,
                "already_booked": True,
                "note": ("the check-in was already booked for "
                         f"{was.strftime('%d %b %Y') if was else 'them'}"
                         + (f" and is now moved to {due.strftime('%d %b %Y')}" if moved else "")
                         + " — confirm that day to them in one short line; do not promise "
                           "it as if new, and do not book again")}
    ctx.db.add(AgentAction(deal_id=None, conversation_id=conv.id, due_at=due,
                           kind=kind, reason=label, dedupe_key=f"check_in:{about}",
                           source="tool"))
    await ctx.db.commit()
    return {"ok": True, "check_in_on": due.strftime("%d %b %Y"), "about": about,
            "already_booked": False,
            "note": "booked — now tell them plainly you'll check in then"}


async def _prepare_quotation(args: dict, ctx: ToolContext) -> dict:
    """A formal written quotation from the cart — what a parish committee needs
    in hand to approve the purchase. Composed in code so the figures can't
    drift; the model sends the text verbatim."""
    import hashlib as _hashlib
    from datetime import timedelta as _td
    if ctx.comparison_pending:
        return {"error": "Confirm the customer's selected option before preparing a quotation."}
    cart = await cartmod.get_cart(ctx.db, ctx.wa_id, ctx.channel)
    if not (cart.get("items") or []):
        return {"error": "cart is empty — add the items with update_cart first"}
    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    if not catalog:
        return {"error": "current Hub catalogue unavailable — ask staff to confirm the quotation"}
    items = []
    for raw in cart["items"]:
        line = hub_client.resolve_hub_line(raw, catalog)
        if not line:
            return {"error": "Hub could not confirm a selected product or price",
                    "item": raw.get("name"), "note": "Confirm the item before preparing a quotation."}
        unit = _to_display(line["unit_price"], ctx, line.get("unit_price_usd"), line.get("prices"))
        if not isinstance(unit, (int, float)) or unit <= 0:
            return {"error": "Hub has no confirmed quotation price", "item": line.get("name")}
        if raw.get("unit_price") is not None and money.exact(raw["unit_price"]) != money.exact(line["unit_price"]):
            return {"error": "Hub price changed since the cart was prepared",
                    "item": line["name"], "note": "Confirm the current price and any previous customer offer with staff before quoting."}
        items.append({"name": line["name"], "quantity": line["quantity"], "unit_price": unit,
                      "made_to_order": bool(line.get("is_producible"))})
    nairobi = datetime.now(timezone.utc) + _td(hours=3)
    number = (f"QT-{nairobi.strftime('%y%m%d')}-"
              f"{_hashlib.sha1(ctx.wa_id.encode()).hexdigest()[:4].upper()}")
    to = (args.get("addressed_to") or "").strip()
    # Asterisk bold renders ONLY on WhatsApp; Messenger/Instagram/web show the
    # literal `*`, so those channels get plain text (the meta addendum's rule).
    star = "*" if _channel_label(ctx) == "whatsapp" else ""
    lines = [f"{star}QUOTATION {number}{star}",
             "Bethany House — Nairobi, Kenya",
             f"Date: {nairobi.strftime('%d %b %Y')}"]
    if to:
        lines.append(f"Prepared for: {to}")
    lines.append("")
    # The offer this customer was PROMISED rides the quotation's lines — a
    # committee must see the figure they will actually be charged.
    try:
        from app.services import promotions as _promo
        promise = await _promo.granted_promise(ctx.redis, ctx.channel, ctx.wa_id)
        pct = float((promise or {}).get("percent") or 0) if promise else 0.0
    except Exception:
        promise, pct = None, 0.0
    raw_lines = list(cart.get("items") or [])
    total = 0.0
    for i, raw in zip(items, raw_lines + [{}] * max(0, len(items) - len(raw_lines))):
        qty = i.get("qty") or i.get("quantity") or 1
        name = i.get("name") or "Item"
        try:
            unit = float(i.get("unit_price"))
            tag = ""
            if pct > 0 and _promo.promise_covers(promise, raw):
                off = _promo.offer_price({"percent": pct, "name": promise.get("name") or "",
                                          "scope": "all"}, unit)
                if off is not None:
                    unit, tag = float(off), f" ({promise.get('name') or 'offer'} −{pct:g}%)"
            total += unit * float(qty)
            lines.append(f"- {name} ×{qty} @ {ctx.currency} {money.num(unit)}{tag} "
                         f"= {ctx.currency} {money.num(unit * float(qty))}")
        except (TypeError, ValueError):
            return {"error": "Could not calculate the selected item's quotation price", "item": name}
    total_s = money.num(total) or str(total)
    tailored = any(bool(i.get("made_to_order")) for i in items)
    lines += ["",
              f"{star}TOTAL: {ctx.currency} {total_s}{star}",
              f"Valid until {(nairobi + _td(days=14)).strftime('%d %b %Y')}.",
              ("Made to order and tailored to your measurements. " if tailored else "")
              + "Delivery is quoted separately by destination."]
    return {"ok": True, "quotation": "\n".join(lines),
            "note": "send this text as your message — at most one warm line before it"}


async def _send_measurement_guide(args: dict, ctx: ToolContext) -> dict:
    """Send the how-to-measure diagram. WhatsApp gets the image natively; Meta
    channels get the link to include with the ask (their DM clients preview it)."""
    url = (settings.measurement_guide_url or "").strip()
    if not url:
        return {"error": "no measurement guide is configured"}
    from app.core.phone import is_plausible_phone as _plausible_phone
    if ctx.channel == "whatsapp" and _plausible_phone(ctx.wa_id):
        async def _go():
            from app.services import messaging as _svc
            try:
                wamid = await _svc._send_waba_image(
                    ctx.wa_id, url, caption="How to take your measurements 📏")
            except (_svc.SendOutcomeUnknown, *_svc._UNKNOWN_AFTER_WRITE):
                wamid = None
            try:
                await _svc.save_outbound_message(
                    ctx.db, ctx.redis, ctx.wa_id, "[image] How-to-measure guide 📏",
                    waba_msg_id=wamid,
                    raw_meta=None if wamid else {"delivery": {"status": "unknown"}})
            except Exception:
                _log.warning("measurement guide outcome could not be mirrored", exc_info=True)
            return {"ok": bool(wamid), "sent_cards": int(bool(wamid)),
                    "delivery": "sent" if wamid else "unknown"}
        if ctx.outbox is not None:
            # with the reply, once it has passed (audit H2); if the image
            # cannot be delivered then, the link rides the reply instead
            if not any(o.get("key") == "measurement_guide" for o in ctx.outbox):
                ctx.outbox.append({"kind": "guide", "key": "measurement_guide", "send": _go,
                                   "names": ["how-to-measure guide"],
                                   "fallback": f"How to take your measurements: {url}"})
            return {"ok": True, "queued": True, "queue_key": "measurement_guide", "sent": "image",
                    "note": "the diagram is queued after review — ask for the figures in one short line without claiming delivery"}
        try:
            result = await _go()
            if result.get("delivery") == "unknown":
                return {**result, "note": "The guide's delivery is uncertain. Do not claim it arrived or send it again."}
            return {"ok": True, "sent": "image",
                    "note": "the diagram is with them — now ask for the figures in one short line"}
        except Exception as exc:
            _log.warning("measurement guide send failed for %s: %s", ctx.wa_id, exc)
            return {"error": "could not send the image — share the figures ask in words instead"}
    return {"ok": True, "guide_url": url,
            "note": "include this link with your ask so they can see how to measure"}


async def _apply_offer(args: dict, ctx: ToolContext) -> dict:
    """Give this customer the running offer, and hand back exact figures.

    Two jobs, and the second is the one that protects the margin: it RECORDS
    the grant, so only a conversation that was actually offered the discount
    carries it into the order. A customer who paid list price without asking is
    never quietly discounted by the team.

    The arithmetic is done here rather than by the model — the whole point of
    the tool is that the number Neema says is the number code computed.
    """
    from app.services import promotions as promo
    campaign = await promo.campaign_now(ctx.redis)
    if not campaign:
        return {"offer": None,
                "say": "There is no offer running — do not invent one. Hold the "
                       "price warmly, sell the value, and hand off if they press."}

    out = {
        "offer": {"name": campaign["name"], "percent": campaign["percent"],
                  "ends_on": campaign["ends_on"]},
    }

    # A promise is recorded ONLY once we have actually quoted the offer to this
    # customer. The grant used to be written here, before the eligibility check
    # below had run — so asking about a product the campaign EXCLUDES recorded a
    # 45-day promise anyway, and Neema said "not covered" in the same breath.
    # The next order they placed, of anything at all, then carried a note
    # telling the team a discount was owed. A blanket discount, earned by
    # asking about the one thing it did not cover.
    #
    # Asking with no product named is a general "what's on?" — stating the
    # campaign IS the quote, so that still grants. Anything else has to earn it.
    wanted = " ".join(_canonical(args.get("product") or "").split()).strip().lower()
    quoted = False
    matched_name = None
    if not wanted:
        # Terms only: nothing is promised until it is quoted on a named item
        # (a no-product call used to grant the whole campaign for 45 days).
        out["granted"] = False
        out["say"] = ("these are the offer's terms only — nothing has been promised. To play "
                      "it, call apply_offer again WITH the item they are buying: it is quoted "
                      "on a named item, once, at the moment it closes the sale")
        return out
    catalog = await svc.catalog_items(ctx.db, ctx.redis)
    toks = _search_tokens(wanted)

    def _words_of(p: dict) -> set:
        return _search_words(" ".join([p.get("name", ""), " ".join(p.get("aliases") or [])]))

    def _clean(name) -> str:
        return " ".join(str(name or "").lower().split())
    # the hub row they named: its exact name, else every word of theirs in its
    # name or aliases (whole words — "oil" never matches "soil"), tightest first
    line = hub_client.resolve_hub_line({"name": wanted, "sku": wanted}, catalog)
    hits = [p for p in catalog if _clean(p.get("name")) == wanted]
    if not hits and line:
        hits = [p for p in catalog if p.get("hub_product_id") == line.get("product_id")]
    if not hits and toks:
        hits = sorted((p for p in catalog if toks.issubset(_words_of(p))),
                      key=lambda p: len(_words_of(p)))
    if not hits:
        out["granted"] = False
        out["not_found"] = (f"no catalogue item matches '{wanted}' — search_catalog it by the "
                            "hub's own name first; nothing has been promised")
        return out
    p = hits[0]
    if not promo.applies_to(campaign, p):
        out["granted"] = False
        out["not_covered"] = (
            f"{p.get('name')} is NOT in this offer. Say so plainly and kindly — quote its "
            "normal price; never stretch the offer to cover it.")
        return out
    # the variant they named, at ITS price; else the product's
    if line and line.get("product_id") == p.get("hub_product_id") and line.get("variant_id"):
        listed = _to_display(line.get("unit_price"), ctx, line.get("unit_price_usd"),
                             prices=line.get("prices"))
        matched_name = line.get("name") or p.get("name")
    else:
        listed = _to_display(p.get("price"), ctx, p.get("price_usd"), prices=p.get("prices"))
        matched_name = p.get("name")
    off = promo.offer_price(campaign, listed) if isinstance(listed, (int, float)) else None
    if off is None:
        out["granted"] = False
        out["not_priced"] = (f"{matched_name} carries no price the offer can be taken from — quote "
                             "its normal price; nothing has been promised")
        return out
    out["product"] = matched_name
    out["product_id"] = p.get("hub_product_id")
    out["variant_id"] = (line or {}).get("variant_id") if line and line.get("product_id") == out["product_id"] else None
    out["list_price"] = listed
    out["offer_price"] = off
    out["currency"] = ctx.currency
    out["say"] = (f"{campaign['name']}: {campaign['percent']}% off — "
                  f"{matched_name} is {_fmt_price(listed, ctx.currency)}, "
                  f"now {_fmt_price(off, ctx.currency)}")
    quoted = True

    # Now, and only now: record the TERMS this customer was actually told — so
    # an order placed after the campaign ends still carries what was said, and
    # a conversation that was never quoted a price carries nothing.
    out["granted"] = (
        await promo.mark_granted(ctx.redis, ctx.channel, ctx.wa_id, campaign, product=matched_name)
        if quoted else False
    )

    # A price we cannot record is a price we cannot honour.
    #
    # The grant is what carries the discount onto the order — the covered lines
    # are pushed with the promised percentage, and the hub charges from it. If
    # writing it failed, the offer would be SAID and then not applied: the
    # customer hears 18,000 and opens a link for 20,000, which is exactly the
    # gap the order side was just fixed to close. Take the offer back out of
    # the answer and quote the normal price instead. Saying a smaller number
    # than we can stand behind is the one outcome with no recovery.
    if quoted and not out["granted"]:
        out.pop("offer_price", None)
        out.pop("say", None)
        out["offer_unavailable"] = (
            "The offer could NOT be recorded, so it cannot be honoured on the "
            "order. Do not mention a discount at all. Quote the normal price, "
            "warmly, and carry on.")

    # The line that stops a discount being spent for nothing.
    out["then"] = ("State it in one breath and ASK FOR THE ORDER in the same "
                   "message — a discount that doesn't get a yes is just lost "
                   "margin. Give it once; never deepen it, never invent a "
                   "second offer, and never offer it again to someone who "
                   "already has it.")
    return out


_HANDLERS = {
    "search_catalog": _search_catalog,
    "apply_offer": _apply_offer,
    "get_cart": _get_cart,
    "update_cart": _update_cart,
    "create_order": _create_order,
    "check_order_status": _check_order_status,
    "capture_customer": _capture_customer,
    "set_lead_source": _set_lead_source,
    "remember": _remember,
    "add_tags": _add_tags,
    "handoff_to_human": _handoff_to_human,
    "raise_complaint": _raise_complaint,
    "check_availability": _check_availability,
    "pause_conversation": _pause_conversation,
    "capture_contact": _capture_contact,
    "whatsapp_checkout_link": _whatsapp_checkout_link,
    "share_catalog": _share_catalog,
    "send_product_cards": _send_product_cards,
    "save_measurements": _save_measurements,
    "church_calendar": _church_calendar,
    "save_parish": _save_parish,
    "prepare_quotation": _prepare_quotation,
    "send_measurement_guide": _send_measurement_guide,
    "schedule_check_in": _schedule_check_in,
}
