"""Today's exchange rates for the currencies the hub does NOT price in.

Owner's rule (2026-09-05): ONE currency per market — KES for Kenya, ZMW for
Zambia, USD everywhere else — and the prompt's one exception: a customer who
asks for prices in their OWN money ("how much is that in rands?") gets the
USD figure converted. The model used to do that from memory, "with
confidence", and the gate (2026-09-25) rightly held every such figure as one
from nowhere — so a Durban customer was told "let me confirm the exact rate
with our team", a promise nobody keeps.

This module makes the conversion a FACT: one fetch a day of USD rates from a
public source, cached in Redis (a stale copy kept a week for the days the
source is down), given to the writer as "Today's rate: 1 USD = 16.43 ZAR"
and to the gate as the rate a figure may be verified against. No rate → no
conversion: the writer says the price is charged in USD and converts at the
day's rate when they pay. The house KES rate (settings.usd_kes_rate) and the
hub's own ZMW prices are never overridden here.
"""
from __future__ import annotations

import json
import logging
import re
import time

import httpx

_log = logging.getLogger("neema.fx")

FX_SOURCE = "https://open.er-api.com/v6/latest/USD"
# The currencies a customer of ours asks for — not KES / USD / ZMW, which the
# hub prices itself.
FX_CURRENCIES = ("ZAR", "NGN", "UGX", "TZS", "GHS", "RWF", "MWK", "BWP", "ETB",
                 "GBP", "EUR", "CAD", "AUD", "SSP", "CDF", "MZN", "NAD", "SZL", "LSL")
_NAMES: dict[str, tuple[str, ...]] = {
    "ZAR": (r"rands?", r"zar", r"south\s+african\s+rands?"),
    "NGN": (r"naira", r"ngn", r"₦"),
    "UGX": (r"ugandan?\s+shillings?", r"ugx", r"ush"),
    "TZS": (r"tanzanian?\s+shillings?", r"tzs", r"tsh"),
    "GHS": (r"cedis?", r"ghs", r"gh₵"),
    "RWF": (r"rwandan?\s+francs?", r"rwf"),
    "MWK": (r"malawian?\s+kwacha", r"mwk"),
    "BWP": (r"pula", r"bwp"),
    "ETB": (r"birr", r"etb"),
    "GBP": (r"pounds?(?:\s+sterling)?", r"sterling", r"gbp", r"£"),
    "EUR": (r"euros?", r"eur", r"€"),
    "CAD": (r"canadian\s+dollars?", r"cad"),
    "AUD": (r"australian\s+dollars?", r"aud"),
    "NAD": (r"namibian\s+dollars?", r"nad"),
    "MZN": (r"meticais?", r"mzn"),
}
_ASK_RE = {
    code: re.compile(r"(?<![A-Za-z])(?:" + "|".join(pats) + r")(?![A-Za-z])", re.IGNORECASE)
    for code, pats in _NAMES.items()
}


def currency_asked(text: str | None) -> str | None:
    """The ISO code of a currency the message names ("in rands", "how much in
    naira", "price in pounds") — None when it names none of ours."""
    t = text or ""
    if not t.strip():
        return None
    for code, rx in _ASK_RE.items():
        if rx.search(t):
            return code
    return None


def asked_before(messages: list | None, last: int = 12) -> str | None:
    """The currency the customer named in one of their recent messages — the
    newest wins. A person who asked "how much in rands?" and then writes "and
    the staff?" is still asking in rands (owner, 2026-12-07: Neema answered
    "we don't have a rand price" on the follow-up, though the hub prices in
    rands). Reads the customer's own turns only, never ours."""
    mine = [m for m in (messages or []) if isinstance(m, dict) and m.get("role") == "user"]
    for m in reversed(mine[-last:]):
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(str(b.get("text") or "") for b in c
                         if isinstance(b, dict) and b.get("type") == "text")
        code = currency_asked(c if isinstance(c, str) else "")
        if code:
            return code
    return None


# "The price HERE", "in our money": the customer wants their own currency
# without naming it. Owner's screenshot, 2026-12-14 (Tanzania): "Bei gani kwa
# hapa tanzania" and ",210 ndo Bei gani sasa" were answered three times with
# the bare USD figure before Neema said the price is charged in USD.
_OWN_MONEY_RE = re.compile(
    r"(?<![A-Za-z])(?:"
    r"(?:in|into|to)\s+(?:our|my)\s+(?:own\s+)?(?:money|currency)"
    r"|local\s+(?:money|currency)"
    r"|(?:pesa|hela|fedha)\s+(?:za|ya)\s+(?:kwetu|hapa|huku|ki[a-z]+)"
    r"|bei\b[^.?!\n]{0,40}\b(?:kwa\s+)?(?:hapa|huku|kwetu)"
    r"|(?:hapa|huku|kwetu)\b[^.?!\n]{0,40}\bbei"
    r"|\d[\d,.]*\s+(?:ndo|ndio|ndiyo|ni)\s+(?:bei|pesa|shilingi|hela)\s+(?:gani|ngapi)"
    r"|shilingi|shillings?"
    r")(?![A-Za-z])", re.IGNORECASE)


def own_money_asked(text: str | None) -> bool:
    """True when the message asks what the price is in the customer's own
    money without naming a currency ("price here in Tanzania", "in our
    money", "210 ndo bei gani"). The caller knows their country."""
    return bool(_OWN_MONEY_RE.search(text or ""))


def own_money_asked_before(messages: list | None, last: int = 6) -> bool:
    """The same, over the customer's own recent messages: asked once, still
    asking."""
    mine = [m for m in (messages or []) if isinstance(m, dict) and m.get("role") == "user"]
    for m in mine[-last:]:
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(str(b.get("text") or "") for b in c
                         if isinstance(b, dict) and b.get("type") == "text")
        if own_money_asked(c if isinstance(c, str) else ""):
            return True
    return False


_KEY = "fx:usd"
_STALE_KEY = "fx:usd:stale"
_mem: dict = {"at": 0.0, "rates": {}}


def _pick(raw: dict) -> dict[str, float]:
    rates = (raw or {}).get("rates") or {}
    out: dict[str, float] = {}
    for code in FX_CURRENCIES:
        try:
            v = float(rates.get(code) or 0)
        except (TypeError, ValueError):
            v = 0.0
        if v > 0:
            out[code] = round(v, 6)
    return out


async def fetch() -> dict[str, float]:
    """One fetch of today's USD rates; {} on any failure."""
    try:
        async with httpx.AsyncClient() as client:
            r = await client.get(FX_SOURCE, timeout=8.0)
        if not r.is_success:
            return {}
        data = r.json()
        if str(data.get("result") or "").lower() != "success":
            return {}
        return _pick(data)
    except Exception as exc:
        _log.info("fx fetch failed: %s", exc)
        return {}


async def rates(redis) -> dict[str, float]:
    """Today's USD rates, cached a day (in Redis, and in process for six
    hours); a stale copy from the last good fetch when the source is down;
    {} when nothing is known — the writer then converts nothing."""
    now = time.time()
    if _mem["rates"] and now - _mem["at"] < 6 * 3600:
        return dict(_mem["rates"])
    if redis is not None:
        try:
            raw = await redis.get(_KEY)
            if raw:
                got = json.loads(raw)
                if got:
                    _mem.update(at=now, rates=got)
                    return dict(got)
        except Exception:
            pass
    got = await fetch()
    if got:
        _mem.update(at=now, rates=got)
        if redis is not None:
            try:
                await redis.set(_KEY, json.dumps(got), ex=24 * 3600)
                await redis.set(_STALE_KEY, json.dumps(got), ex=7 * 24 * 3600)
            except Exception:
                pass
        return dict(got)
    if redis is not None:
        try:
            raw = await redis.get(_STALE_KEY)
            if raw:
                got = json.loads(raw)
                _mem.update(at=now, rates=got)
                return dict(got)
        except Exception:
            pass
    return {}


# ── THE HUB'S OWN RATE (owner, 2026-11-16: "quote rands from the hub rates") ──
# The hub's Currencies page sets a customer price per currency ("KES 6.50 =
# 1 ZAR") and the hub writes each product's price in that currency from it.
# Neema reads those product prices already. The rate is taken FROM them — the
# KES price over the rand price, across the catalogue — so there is one place
# to change a rate (the hub) and nothing here to keep in step. A currency the
# hub prices in is never converted at the public feed's rate.
HUB_MIN_SAMPLES = 3
HUB_NEWEST = 9                # the current rate is read from this many of the newest products


def hub_kes_per_unit(catalog: list | None) -> dict[str, float]:
    """KES per 1 unit of each currency the hub prices in, read from the
    catalogue's own price rows: {"ZAR": 6.5, "GBP": 150.0, "ZMW": 7.14}.
    The middle value across products (a single odd row cannot move it); a
    currency on fewer than HUB_MIN_SAMPLES products is left out."""
    from statistics import median
    seen: dict[str, list[tuple[float, float]]] = {}
    for p in catalog or []:
        prices = p.get("prices") if isinstance(p, dict) else None
        if not isinstance(prices, dict):
            continue
        try:
            kes = float(prices.get("KES") or p.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if kes < 500:          # tiny prices round too coarsely to read a rate from
            continue
        for code, amount in prices.items():
            code = str(code).upper()
            if code in ("KES", "USD"):
                continue
            try:
                amt = float(amount or 0)
            except (TypeError, ValueError):
                continue
            if amt > 0:
                try:
                    newness = float(p.get("hub_product_id") or 0)
                except (TypeError, ValueError):
                    newness = 0.0
                seen.setdefault(code, []).append((newness, kes / amt))
    # THE RATE THE HUB IS WRITING NOW (owner's hub screen, 2026-11-16): the
    # hub converts a product with no price of its own at the customer rate,
    # and "a price typed on a product always holds" — so older products keep
    # the rate of the day they were priced (62 kwacha rows at KES 5.00, from
    # August, beside 37 at today's 7.14). The current rate is read from the
    # NEWEST products, not from all of them.
    out: dict[str, float] = {}
    for code, rows in seen.items():
        if len(rows) < HUB_MIN_SAMPLES:
            continue
        newest = [r for _, r in sorted(rows, key=lambda x: x[0], reverse=True)[:HUB_NEWEST]]
        out[code] = round(median(newest), 2)
    return out


# The last rates read from the hub's catalogue, kept in the process so the
# places that convert without a catalogue in hand (a missing kwacha row, the
# gate) use the hub's rate and not a number typed into settings.
_HUB_PER: dict = {"rates": {}, "mark": None}


def remember(catalog: list | None) -> None:
    """Note the hub's rates from a catalogue that was just read. Cheap: it
    recomputes only when the catalogue's size or first row changed. Never
    raises; an unreadable catalogue leaves the last good rates in place."""
    try:
        if not catalog:
            return
        first = catalog[0] if isinstance(catalog[0], dict) else {}
        mark = (len(catalog), first.get("hub_product_id"), str(first.get("prices")))
        if mark == _HUB_PER["mark"]:
            return
        got = hub_kes_per_unit(catalog)
        if got:
            _HUB_PER.update(rates=got, mark=mark)
    except Exception as exc:
        _log.info("hub rates not remembered: %s", exc)


def hub_per(code: str, default: float | None = None) -> float | None:
    """KES per 1 unit of `code` as the hub last showed it, else `default`."""
    v = _HUB_PER["rates"].get(str(code).upper())
    return float(v) if v else default


def hub_rates(catalog: list | None, usd_kes_rate: float = 100) -> dict[str, float]:
    """The hub's rates as "1 USD = N <currency>", the shape the writer and the
    gate already use: the house KES-per-USD over the hub's KES-per-unit."""
    out: dict[str, float] = {}
    for code, kes_per in hub_kes_per_unit(catalog).items():
        if kes_per > 0:
            out[code] = round(float(usd_kes_rate or 100) / kes_per, 6)
    return out


def hub_line(code: str, rate: float, kes_per: float) -> str:
    """What the writer is told when the customer asked for a currency the HUB
    prices in: our own rate, whole units, no "today's rate"."""
    eg = round(convert_usd(130, rate))
    return (f"\n\n(They asked for prices in {code}. OUR RATE, set by Bethany House: "
            f"KES {kes_per:g} = 1 {code} (that is 1 USD = {rate:.4f} {code}). Convert from the "
            f"price you are quoting and round to the whole {code}: e.g. $130 = {eg:,} {code}. "
            "This is our own price, not a market rate: do not say \"today's rate\" or "
            "\"approximately\", and never promise to confirm it.)")


def standing_line(code: str, rate: float, kes_per: float) -> str:
    """What the writer is told on every turn with a customer whose own
    country's money the HUB prices in, when they have not asked for it: the
    rate is on hand, so "we don't have a rand price" is never said (owner,
    2026-12-07: "We have Rands prices"). USD stays the price that leads."""
    eg = round(convert_usd(130, rate))
    return (f"\n\n(This customer's own money is {code}, and WE PRICE IN {code}. OUR RATE, set "
            f"by Bethany House: KES {kes_per:g} = 1 {code} (that is 1 USD = {rate:.4f} {code}). "
            f"Keep quoting in USD as you do; the moment they ask for a price in {code}, give "
            f"it: convert from the USD price you are quoting and round to the whole {code}, "
            f"e.g. $130 = {eg:,} {code}. Never say we have no {code} price, never call it "
            "\"today's rate\" or \"approximately\", and never promise to confirm it.)")


def convert_usd(usd: float, rate: float) -> float:
    """The figure the arithmetic gives, to the cent — never tidied."""
    return round(float(usd) * float(rate), 2)


def context_line(code: str, rate: float) -> str:
    """What the writer is told when the customer asked for their own money."""
    return (f"\n\n(They asked for prices in {code}. TODAY'S RATE: 1 USD = {rate:g} {code} "
            f"(fetched today from a public source). Convert from the USD price only — "
            f"the figure the arithmetic gives, e.g. $120 = {convert_usd(120, rate):,.2f} {code} "
            f"— and say it is today's rate; USD stays the currency of record. Never "
            "promise to 'confirm the rate' — this IS the rate.)")


def hub_only_line(code: str) -> str:
    """The customer asked for a currency the hub does not price in. We go by
    the hub's rates only (owner, 2026-11-16), so there is nothing to convert
    with: the price is in USD."""
    return (f"\n\n(They asked for prices in {code}. We do not price in {code}: give the USD "
            "price and say plainly that it is charged in USD and their bank or payment "
            f"service converts it when they pay. Give NO figure in {code} — not from memory, "
            "not from a market rate — and never promise to confirm a rate.)")


def no_rate_line(code: str) -> str:
    return (f"\n\n(They asked for prices in {code} and no rate is available today: give the "
            "USD price and say it is charged in USD and converts at the day's rate when "
            "they pay. Never invent a rate, never promise to confirm one with the team.)")
