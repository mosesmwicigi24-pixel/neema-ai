"""Quote → follow-up: the price Neema gave, and then silence.

30 days of evidence (2026-10-10): 1,582 conversations went quiet right after
Neema quoted a price, and only 8% ever heard from her again — the deal scribe
planned a follow-up only when Neema promised something or the customer named
a time. An unanswered quote planned nothing. Follow-ups that WERE sent got a
reply within 72 h 39% of the time.

This module plans ONE follow-up per deal when a turn's reply quoted a stock
item at a price taken from that turn's own catalogue results, and the
customer then says nothing:

  · timed ~4 h after the quote, moved out of quiet hours (20:00–08:00
    Nairobi), and never planned when that lands outside Meta's 24-hour
    customer-service window (with an hour's margin) — no template, no nag;
  · the text is composed HERE, in code, from the quoted rows — the item
    names and figures of the quote, in its currency, nothing else — and ends
    with one question that moves to the order ("Shall I reserve it?"),
    Swahili + English when the customer wrote Swahili;
  · cancelled when the customer replies first (scribe time AND send time),
    never planned for a human-held thread, never when an order was placed,
    never stacked: one pending action per deal (a newer quote replaces the
    older one; a promise-based follow-up is never overridden by it).

Rides the existing actions pipeline (services/actions.py): the 60 s leader-
locked loop sends it when AGENT_INITIATIVE is on and the sensitivity gate
passes, otherwise it waits visibly for a human tap. QUOTE_FOLLOW_UP_ENABLED
switches the planning off without a deploy.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import func as sa_func, or_, select

from app.core import money

_log = logging.getLogger("neema.deals")

QUOTE_KIND = "quote_follow_up"
QUOTE_FOLLOW_UP_HOURS = 4
WINDOW_HOURS = 24
# Never land in the last hour of the window — the send may take a tick or two.
WINDOW_MARGIN = timedelta(hours=1)
CHANNELS = ("whatsapp", "messenger", "instagram")
MAX_ITEMS = 3

QUOTE_META = "verified_quote"
_CLAUSE_BREAK = re.compile(r"(?<=[.!?])\s+|[;\n]")
_SIZE_WORDS = frozenset({"small", "medium", "large", "xl", "xxl"})
_FINISH_WORDS = frozenset({"gold", "silver", "black", "white", "red", "blue", "purple"})
_STOP_WORDS = frozenset({"the", "a", "an", "of", "and", "with", "for", "or"})


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[^\W_]+", text.casefold())
    return ["gold" if w == "golden" else w[:-1] if len(w) > 3 and w.endswith("s") else w
            for w in words]


def _stock_rows(tools: list) -> list[dict]:
    rows = []
    for entry in tools:
        result = entry.get("out")
        if entry.get("tool") != "search_catalog" or not isinstance(result, dict):
            continue
        for row in result.get("results") or []:
            if not isinstance(row, dict) or not row.get("name") or row.get("made_to_order") or row.get("match") == "partial":
                continue
            currency = str(row.get("currency") or result.get("currency") or "").upper()
            if not currency:
                continue
            for variant in row.get("variants") or [{}]:
                label = variant.get("label")
                rows.append({
                    "name": row["name"],
                    "label": label,
                    "product_id": row.get("product_id"),
                    "variant_id": variant.get("variant_id"),
                    "sku": variant.get("sku") or row.get("sku"),
                    "currency": currency,
                    "price": money.exact((variant if label else row).get("price")),
                    "quantity": (variant if label else row).get("quantity"),
                    "comparison_option": bool(row.get("comparison_option")),
                })
    return rows


def _name_score(text: str, row: dict) -> int:
    said = _tokens(text)
    name = _tokens(row["name"])
    name_words = set(name) - _STOP_WORDS
    spoken = set(said)
    label = row["label"]
    if label:
        label_words = _tokens(label)
        label_has_name = label_words[:len(name)] == name
        if label_has_name and f" {' '.join(label_words)} " in f" {' '.join(said)} ":
            return 40 + len(label_words)
        options = set(label_words[len(name):] if label_has_name else label_words) - name_words - _STOP_WORDS
        if not options or not options <= spoken or not spoken & name_words:
            return 0
        return 20 + len(options) + len(spoken & name_words)
    if f" {' '.join(name)} " in f" {' '.join(said)} ":
        return 10 + len(name)
    attributes = name_words & (_FINISH_WORDS | _SIZE_WORDS)
    if not attributes <= spoken:
        return 0
    # Accept reordered Hub names and familiar short names with their finish.
    overlap = spoken & (name_words - attributes)
    if len(overlap) >= 2 or (attributes and overlap):
        return 2 + len(overlap) + len(attributes)
    # A size by itself can name the other of two explicitly quoted sizes.
    if attributes & _SIZE_WORDS and spoken <= (_STOP_WORDS | _SIZE_WORDS | {"is", "at", "cost"}):
        return 1
    return 0


def _find_row(text: str, rows: list[dict]) -> dict | None:
    matches = [(score, row) for row in rows if (score := _name_score(text, row))]
    if not matches:
        return None
    best = max(score for score, _ in matches)
    distinct = {
        (row["product_id"], row["variant_id"], row["sku"], row["name"], row["label"], row["price"]): row
        for score, row in matches if score == best
    }
    return next(iter(distinct.values())) if len(distinct) == 1 else None


def _granted_price(tools: list, row: dict) -> float | None:
    for entry in reversed(tools):
        result = entry.get("out")
        if entry.get("tool") != "apply_offer" or not isinstance(result, dict) or result.get("granted") is not True:
            continue
        if (result.get("currency") == row["currency"]
                and result.get("product_id") == row["product_id"]
                and result.get("variant_id") == row["variant_id"]
                and row["product_id"] is not None):
            return money.exact(result.get("offer_price"))
    return None


def extract_quote(tools: list | None, reply: str) -> list[dict]:
    """Return only unambiguous stock lines actually priced in the reply."""
    from app.agent import review

    tools = [entry for entry in tools or [] if isinstance(entry, dict)]
    rows = _stock_rows(tools)
    if not reply or not rows:
        return []
    quotes = {}
    for clause in _CLAUSE_BREAK.split(reply):
        mentions = list(review._MONEY_RE.finditer(clause))
        for i, mention in enumerate(mentions):
            start = mentions[i - 1].end() if i else 0
            stop = mentions[i + 1].start() if i + 1 < len(mentions) else len(clause)
            before, after = clause[start:mention.start()], clause[mention.end():stop]
            figures = review.money_with_currency(mention.group())
            if not figures:
                continue
            currency, amount = figures[0]
            row = _find_row(before, rows)
            if row is None and re.match(r"^\s*(?:each\s+)?(?:for|per)\s+", after, re.IGNORECASE):
                row = _find_row(after, rows)
            if row is None or row["currency"] != currency:
                continue
            price_context = f"{before}{mention.group()}{after.split(',')[0]}"
            claims = review.amount_claims(price_context, [])
            role = claims[0]["role"] if claims else "item"
            if role in ("budget", "deposit"):
                continue
            quantity_text = re.sub(r"\b\d+\s*[- ]?\s*(?:inch(?:es)?|cm|mm)\b", "", before, flags=re.IGNORECASE)
            quantity = review.quantities(quantity_text)
            if not quantity and role in ("total", "each"):
                quantity = review.quantities(after)
            if len(quantity) > 1:
                continue
            qty = quantity[0] if quantity else (row.get("quantity") or 1)
            # A quantity returned by the tool is verified from the customer
            # words. Do not bind a reply that contradicts those terms.
            if row.get("quantity") and qty != row["quantity"]:
                continue
            prices = (row["price"], _granted_price(tools, row))
            price = next((price for price in prices if price and (
                money.exact(price * qty) == money.exact(amount)
                if role == "total" or (qty > 1 and role != "each" and quantity)
                else money.exact(price) == money.exact(amount)
            )), None)
            if price is None:
                continue
            name = row["name"]
            if row["label"]:
                label = row["label"]
                name = label if row["name"].casefold() in label.casefold() else f"{name} ({label})"
            quote = {"name": name, "price": price, "currency": currency, "quantity": qty}
            quote.update({key: row[key] for key in ("product_id", "variant_id", "sku") if row[key] is not None})
            if row.get("comparison_option"):
                quote["comparison_option"] = True
            identity = (row["product_id"], row["variant_id"], name)
            # If the same line is quoted at incompatible terms, do not follow it up.
            if identity not in quotes:
                quotes[identity] = quote
            elif quotes[identity] != quote:
                quotes[identity] = None
    verified = [quote for quote in quotes.values() if quote is not None]
    return verified[:8] if any(q.get("comparison_option") for q in verified) else verified[:MAX_ITEMS]


def accepted_quote(tools: list | None, reply: str) -> list[dict]:
    """Quote planning must never prevent an already-accepted reply from being filed."""
    try:
        return extract_quote(tools, reply)
    except (AttributeError, IndexError, TypeError, ValueError, OverflowError):
        _log.warning("could not read the quote in an accepted reply", exc_info=True)
        return []


async def latest_for_checkout(db, channel: str, key: str) -> list[dict]:
    """The last outbound message is the quote the current confirmation can refer to."""
    from app.models.message import Message, MsgDirection, MsgSender

    contact = Message.wa_id == key if channel == "whatsapp" else Message.external_id == key
    message = (await db.execute(select(Message).where(
        Message.channel == channel, contact, Message.direction == MsgDirection.outbound,
    ).order_by(Message.created_at.desc(), Message.id.desc()).limit(1))).scalars().first()
    if message is None or message.sender != MsgSender.ai or not isinstance(message.raw_meta, dict):
        return []
    quote = message.raw_meta.get(QUOTE_META)
    return quote if isinstance(quote, list) else []


async def verified_followup_quote(db, conv, text: str) -> list[dict]:
    """Carry the original terms if an unedited quote follow-up is accepted."""
    from app.models.person import Person

    key = conv.wa_id if conv.channel == "whatsapp" else conv.external_id
    quote = await latest_for_checkout(db, conv.channel, key)
    if not quote:
        return []
    person = await db.get(Person, conv.person_id) if conv.person_id else None
    name = first_name(getattr(person, "display_name", None))
    return quote if text in (compose(quote, name=name), compose(quote, name=name, swahili=True)) else []


def _join(parts: list[str], word: str) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + f" {word} " + parts[-1]


def compose(quote: list[dict], *, name: str | None = None, swahili: bool = False) -> str:
    """The follow-up, composed from the quote and nothing else.

    Short, warm, names the item(s) at the price(s) already given — same
    currency, the figures untouched — and ends with ONE question that moves
    to the order. Swahili first, then the English, when they wrote Swahili."""
    comparison = any(q.get("comparison_option") for q in quote)
    items = [q for q in quote if q.get("name") and q.get("price") is not None][:8 if comparison else MAX_ITEMS]
    if not items:
        return ""
    hi = f" {name}" if name else ""
    it = "it" if len(items) == 1 and items[0].get("quantity", 1) == 1 else "them"
    def line(q, *, sw=False):
        qty = q.get("quantity", 1)
        price = money.fmt(q["price"], q["currency"])
        if qty == 1:
            return f"{q['name']} kwa {price}" if sw else f"the {q['name']} at {price}"
        return (f"{qty} × {q['name']} kwa {price} kila moja" if sw
                else f"{qty} × {q['name']} at {price} each")

    if comparison:
        options = [f"{q.get('quantity', 1)} × {q['name']} = "
                   f"{money.fmt(q['price'] * q.get('quantity', 1), q['currency'])}"
                   for q in items]
        if swahili:
            return f"Habari{hi} 🙏 Chaguo tulizojadili: " + ", ".join(options) + ". Ungependa nukuu ya ipi?"
        return f"Hi{hi} 🙏 The options we discussed: " + ", ".join(options) + ". Which would you like quoted?"
    en_items = _join([line(q) for q in items], "and")
    if not swahili:
        return (f"Hi{hi} 🙏 Just following up on {en_items} I shared earlier. "
                f"Shall I reserve {it} for you?")
    sw_items = _join([line(q, sw=True) for q in items], "na")
    return (f"Habari{hi} 🙏 Nafuatilia tu bei niliyokutajia: {sw_items}. Nikuwekee?\n"
            f"(Just following up on {en_items} — shall I reserve {it} for you?)")


def reason_for(quote: list[dict]) -> str:
    what = "; ".join(f"{q['name']} {money.fmt(q['price'], q['currency'])}" for q in quote)
    return f"Quote follow-up: Neema quoted {what} and the customer has not replied"[:500]


def plan_due(last_inbound: datetime | None, now: datetime,
             hours: float = QUOTE_FOLLOW_UP_HOURS) -> datetime | None:
    """When to follow up — or None when no good moment exists inside the
    24-hour window (never planned to land after it closes)."""
    from app.services.hub_events import is_quiet_hours, next_morning_utc
    if last_inbound is None:
        return None
    if last_inbound.tzinfo is None:
        last_inbound = last_inbound.replace(tzinfo=timezone.utc)
    due = now + timedelta(hours=hours)
    if is_quiet_hours(due):
        due = next_morning_utc(due)
    if due > last_inbound + timedelta(hours=WINDOW_HOURS) - WINDOW_MARGIN:
        return None
    return due


def first_name(display_name: str | None) -> str | None:
    from app.services.names import address_name
    address = address_name(display_name)
    return address if 2 <= len(address) <= 40 else None


async def order_placed_recently(db, conv, now: datetime, hours: int = WINDOW_HOURS) -> bool:
    from app.models.order_event import OrderEvent
    conds = []
    if getattr(conv, "person_id", None) is not None:
        conds.append(OrderEvent.person_id == conv.person_id)
    if conv.channel == "whatsapp" and conv.wa_id:
        conds.append(OrderEvent.wa_id == conv.wa_id)
    if not conds:
        return False
    n = (await db.execute(select(sa_func.count()).select_from(OrderEvent).where(
        or_(*conds), OrderEvent.created_at >= now - timedelta(hours=hours)))).scalar_one()
    return bool(n)


def _ordered_this_turn(tools: list | None) -> bool:
    for e in tools or []:
        if isinstance(e, dict) and e.get("tool") == "create_order":
            out = e.get("out")
            if isinstance(out, dict) and not out.get("error"):
                return True
    return False


async def customer_replied_since(db, conv, since: datetime) -> bool:
    from app.models.message import Message, MsgDirection
    n = (await db.execute(select(sa_func.count()).select_from(Message).where(
        Message.conversation_id == conv.id,
        Message.direction == MsgDirection.inbound,
        Message.created_at > since))).scalar_one()
    return bool(n)


def _reachable(conv) -> bool:
    if conv.channel not in CHANNELS:
        return False
    if conv.channel == "whatsapp":
        from app.core.phone import is_plausible_phone
        return bool(conv.wa_id) and is_plausible_phone(conv.wa_id)
    return bool(conv.external_id)


async def _pending(db, deal_id):
    from app.models.agent_action import AgentAction
    return (await db.execute(select(AgentAction).where(
        AgentAction.deal_id == deal_id,
        AgentAction.status.in_(("planned", "needs_approval"))))).scalars().all()


async def cancel_pending(db, deal, why: str) -> int:
    """Veto the deal's pending quote follow-up(s) — the customer spoke."""
    n = 0
    for row in await _pending(db, deal.id):
        if row.kind == QUOTE_KIND:
            row.status = "vetoed"
            row.reason = f"{row.reason or ''} [{why}]"[:1000]
            n += 1
    return n


async def on_turn(db, conv, deal, *, quote: list[dict], inbound_text: str,
                  tools: list | None, reply: str = "",
                  now: datetime | None = None) -> str:
    """File a turn's quote. Returns what happened (for logs and tests):
    'planned' or the reason nothing was planned. Never commits — the scribe
    owns the transaction."""
    from app.core.config import settings
    from app.models.agent_action import AgentAction
    from app.models.conversation import InterceptMode
    from app.services.hub_events import _last_inbound_at
    now = now or datetime.now(timezone.utc)
    # The customer spoke: an older quote's nudge is answered by this turn.
    if (inbound_text or "").strip():
        await cancel_pending(db, deal, "customer replied")
    if not quote:
        return "no quote"
    from app.services.declines import customer_declined
    if customer_declined(inbound_text):
        # Neema's reply may offer a cheaper item — that is her answer; a
        # "Shall I reserve it?" four hours later is chasing a no.
        return "customer declined"
    if not settings.quote_follow_up_enabled:
        return "disabled"
    if conv.intercept_mode != InterceptMode.ai:
        return "thread not in AI mode"
    if not _reachable(conv):
        return "channel not reachable"
    if deal.status != "open" or (deal.stage or "") in ("won", "proposal"):
        return "deal settled"
    if _ordered_this_turn(tools) or await order_placed_recently(db, conv, now):
        return "order placed"
    pending = [r for r in await _pending(db, deal.id) if r.kind != QUOTE_KIND]
    if pending:
        return "another follow-up already pending"
    due = plan_due(await _last_inbound_at(db, conv), now)
    if due is None:
        return "no moment left inside the 24h window"
    # A newer quote replaces the older nudge: one pending per deal, and its
    # created_at is THIS quote (the send-time "did they reply since?" check).
    await cancel_pending(db, deal, "superseded by a newer quote")
    name = None
    if conv.person_id is not None:
        from app.models.person import Person
        person = await db.get(Person, conv.person_id)
        name = first_name(getattr(person, "display_name", None))
    from app.agent.voice import looks_swahili
    swahili = looks_swahili(inbound_text) or looks_swahili(reply)
    db.add(AgentAction(deal_id=deal.id, conversation_id=conv.id, due_at=due,
                       kind=QUOTE_KIND, reason=reason_for(quote),
                       draft=compose(quote, name=name, swahili=swahili),
                       dedupe_key=f"buying:{deal.id}", source="scribe"))
    return "planned"


async def stale_reason(db, conv, action, *, in_window: bool,
                       now: datetime | None = None) -> str | None:
    """At send time: why this quote follow-up must NOT go (it is vetoed,
    not parked) — None when it still stands."""
    from app.models.conversation import InterceptMode
    now = now or datetime.now(timezone.utc)
    if conv.intercept_mode != InterceptMode.ai:
        return "thread is not in AI mode"
    created = action.created_at
    if created is not None and created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if created is not None and await customer_replied_since(db, conv, created):
        return "customer replied"
    if await order_placed_recently(db, conv, now):
        return "order placed"
    if not in_window:
        return "24h window closed"
    if not (action.draft or "").strip():
        return "no composed text"
    return None
