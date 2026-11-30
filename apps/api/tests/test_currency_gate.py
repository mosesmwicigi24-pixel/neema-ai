"""Currency display gate (pure + light async, no DB).

Rule: Kenya (+254) customers are quoted KES; everyone else — and all
Messenger/IG, which carry no phone — is quoted USD. USD prefers the hub's own
`price_usd`, falling back to KES / usd_kes_rate — to the cent, never rounded to
a whole dollar — when the hub has none.
Conversion happens in the tools; the LLM only quotes what it's handed.
"""
import asyncio
from types import SimpleNamespace

from app.agent import tools
from app.agent.tools import _display, _to_display, _cart_display
from app.agent.prompt import build_system_prompt


def _ctx(currency="KES", rate=100):
    # The converters only read .currency/.usd_rate (+ .db/.redis for the USD cart
    # path), so a light stub is enough.
    return SimpleNamespace(currency=currency, usd_rate=rate, db=None, redis=None)


def test_display_converts_only_for_usd():
    usd, kes = _ctx("USD"), _ctx("KES")
    assert _display(10000, usd) == 100      # 10000 / 100
    assert _display(12345, usd) == 123.45   # to the cent — never a whole-dollar 123
    assert _display(10000, kes) == 10000    # Kenya sees raw KES
    assert _display(None, usd) is None      # missing price stays missing


def test_display_respects_rate_and_bad_input():
    assert _display(10000, _ctx("USD", rate=125)) == 80
    assert _display(10000, _ctx("USD", rate=0)) == 100   # rate 0 → fall back to 100
    assert _display("not-a-number", _ctx("USD")) == "not-a-number"


def test_display_small_items_keep_cents_never_zero_dollars():
    """A KES 20 plastic communion cup was rounding to '$0' and the agent told a
    customer cups were free — small USD amounts keep cents, never zero."""
    usd = _ctx("USD", rate=100)
    assert _display(20, usd) == 0.2       # KES 20 → $0.20, not $0
    assert _display(50, usd) == 0.5
    assert _display(99, usd) == 0.99
    assert _display(1, usd) == 0.01       # never rounds below a cent
    assert _display(100, usd) == 1        # a whole amount reads whole
    assert _display(1250, usd) == 12.5    # KES 1,250 is $12.50, not $13
    assert _display(0, usd) == 0          # genuinely zero stays zero
    # A hub USD price under a dollar keeps its cents too
    assert _to_display(None, usd, price_usd=0.5) == 0.5
    assert _to_display(None, usd, price_usd=130) == 130
    # The hub's own USD figure passes through untouched — never rounded up
    assert _to_display(None, usd, price_usd=4.5) == 4.5
    assert _to_display(None, usd, price_usd=12.75) == 12.75


def test_to_display_prefers_hub_usd_else_divides():
    usd, kes = _ctx("USD"), _ctx("KES")
    assert _to_display(10000, usd, price_usd=95) == 100    # KES/100 wins (owner, 2026-11-14)
    assert _to_display(10000, usd, price_usd=None) == 100  # no hub USD → /rate
    assert _to_display(10000, usd, price_usd=0) == 100     # 0/invalid → /rate
    assert _to_display(10000, usd, price_usd="bad") == 100
    assert _to_display(10000, kes, price_usd=95) == 10000  # Kenya ignores USD


def test_cart_display_kes_is_untouched():
    cart = {"items": [{"name": "Cassock", "qty": 2, "unit_price": 12000,
                       "hub_product_id": 7}]}
    items, total = asyncio.run(_cart_display(cart, _ctx("KES")))
    assert items[0]["unit_price"] == 12000 and total == 24000


def test_cart_display_usd_follows_the_kes_price_and_sums_lines(monkeypatch):
    async def fake_catalog(db, redis):
        return [{"hub_product_id": 7, "price": 12000, "price_usd": 95}]
    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    cart = {"items": [{"name": "Cassock", "qty": 2, "unit_price": 12000,
                       "hub_product_id": 7}]}
    items, total = asyncio.run(_cart_display(cart, _ctx("USD")))
    # THE KES PRICE IS THE TRUTH (owner, 2026-10-02): the hub's $95 on KES
    # 12,000 is a stale figure (past 5% of 120) — the cart says $120
    assert items[0]["unit_price"] == 120
    assert total == 240                      # 120 * 2, summed from the line
    assert cart["items"][0]["unit_price"] == 12000   # original untouched


def test_search_catalog_public_comment_price_is_usd(monkeypatch):
    """A customer abroad, or one nobody has placed (ctx USD), is quoted USD
    alone — the hub's own figure. One currency, never two."""
    from app.agent import tools
    from app.agent.tools import _search_catalog, ToolContext

    async def fake_catalog(db, redis):
        return [{"name": "Doctoral Gown", "sku": "DG1", "price": 13000, "price_usd": 130,
                 "category": "gowns", "product_type": "variable", "is_producible": True}]

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    ctx = ToolContext(db=None, redis=None, wa_id="PSID", currency="USD")   # Meta → USD
    r = asyncio.run(_search_catalog({"query": "gown"}, ctx))["results"][0]
    assert r["price"] == 130 and r["currency"] == "USD"


def test_prompt_is_currency_aware():
    assert "US Dollars (USD)" in build_system_prompt(currency="USD")
    assert "Kenyan Shillings (KES)" in build_system_prompt(currency="KES")


def test_business_info_injected_only_when_set(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "business_info", "We're on Biashara St, Nairobi CBD; open Mon–Sat.",
                        raising=False)
    p = build_system_prompt(currency="KES")
    assert "Biashara St" in p and "ABOUT BETHANY HOUSE" in p   # facts Neema can quote
    monkeypatch.setattr(settings, "business_info", "", raising=False)
    assert "ABOUT BETHANY HOUSE" not in build_system_prompt(currency="KES")   # nothing injected


def test_prompt_payment_and_fulfilment_are_country_specific():
    """Paybill/M-Pesa-link payment is a KENYAN thing; international customers get
    route discovery (WU/Mukuru + handoff) and courier shipping — never
    'delivery or pickup?'. Vestment expertise appears for both."""
    ke = build_system_prompt(currency="KES")
    intl = build_system_prompt(currency="USD")

    assert "M-Pesa payment link" in ke and "ask: delivery or pickup?" in ke
    assert "KES 350" in ke and "3kg" in ke              # fee baseline + parcel advisory
    assert "Western Union" not in ke                     # no intl routes for Kenyans
    assert "THE ORDER JOURNEY" in ke                     # greet → need → order → shipping…
    assert "ready to make payment" in ke                 # soft two-step close
    assert "quick communication" in ke                   # contacts shared after the link
    assert "TWO-STEP close" in intl                      # ready-gate abroad too

    assert "Western Union" in intl and "Mukuru" in intl  # discover the route
    assert "Do NOT present the KES payment link" in intl
    # payment-before-delivery must be explicit abroad too (the Joseph Elias fix):
    # instalments are a way to pay BEFORE delivery, never 'no fee before delivery'
    assert "PAYMENT IS COMPLETED BEFORE DELIVERY" in intl
    assert "pay BEFORE delivery over time, NOT to receive first" in intl
    for p in (ke, intl):                                 # global anti-stall + photo-price guards
        assert "NEVER STALL on something you already know" in p
        assert "quote THAT item's price plainly" in p
    assert 'never ask "delivery or pickup?"' in intl     # courier talk instead
    assert "DHL" in intl and "KES 350" not in intl       # no Kenyan fee language abroad

    for p in (ke, intl):                                 # clergy-wear expertise everywhere
        assert "CLERGY WEAR EXPERTISE" in p and "full set" in p.lower()
        assert "chasuble" in p.lower() and "OVERLAY" in p
        assert "never open with" in p                    # customer-led quantities


def test_prompt_carries_official_contacts_verbatim(monkeypatch):
    """A garbled digit or an invented wa.me link sends a customer to a stranger —
    the exact contacts ride in the prompt with a never-hand-type rule."""
    from app.core.config import settings
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "+254727891989", raising=False)
    monkeypatch.setattr(settings, "whatsapp_handoff_alt", "+254785490805", raising=False)
    p = build_system_prompt(currency="USD")
    assert "OUR OFFICIAL CONTACTS" in p
    assert "WhatsApp: +254727891989" in p
    assert "Phone / calls: +254785490805" in p
    assert "NEVER type a phone number or wa.me link from memory" in p
    # unset → no contacts BLOCK, no empty scaffolding. (Assert on the block's
    # own text, not the bare phrase: rules elsewhere legitimately refer to
    # "OUR OFFICIAL CONTACTS" by name — e.g. the shared-contact rule that hands
    # both lines to a customer who gives us theirs.)
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "", raising=False)
    monkeypatch.setattr(settings, "whatsapp_handoff_alt", "", raising=False)
    monkeypatch.setattr(settings, "official_numbers", "", raising=False)
    blank = build_system_prompt(currency="USD")
    assert "quote EXACTLY as written, digit for digit" not in blank
    assert "WhatsApp: +" not in blank and "Phone / calls:" not in blank


def test_prompt_location_answers_build_rapport_never_open_negative():
    """'Where are you?' gets warmth + worldwide reach + an invitation for their
    city — never 'we have no branch in…'. Naming their place earns one warm line
    of appreciation, then confident specifics (DHL, 3–7 days from Nairobi)."""
    # Location guidance is now COUNTRY-SPECIFIC: Kenyans get the physical shop
    # plainly (they can walk in); everyone else gets one-home-worldwide-reach.
    p = build_system_prompt(currency="USD")
    assert "ONE HOME, WORLDWIDE REACH" in p
    assert "NEVER" in p and "what we don't have" in p
    assert "grateful you chose to be served by us" in p
    assert "3–7 days" in p and "DHL" in p
    assert "rapport without gushing" in p                # the balance rule
    ke = build_system_prompt(currency="KES")
    assert "OUR NAIROBI SHOP" in ke
    assert "Sonalux Building" in ke and "Moi Avenue" in ke
    assert "rapport without gushing" in ke
    # Kenyan shop details never leak into the international prompt
    assert "Sonalux Building" not in p


def test_prompt_sells_with_keen_reading_not_menu_dumps():
    """The Jacky Ebot transcript: 'wine cups' split into wine + cups, full menu
    dumped twice, wine bottles pushed uninvited. The consultant rules forbid all
    three, for every market."""
    for currency in ("KES", "USD"):
        p = build_system_prompt(currency=currency)
        assert "KEEN READING" in p
        assert "wine cups" in p                      # compound name = ONE product
        assert "NEVER dump the menu" in p
        assert "READ THE ROOM" in p                  # mood-adaptive service
        assert "sacred errand" in p                  # devotional calm preserved
        assert "offered only AFTER their stated need" in p   # upsell discipline


def test_prompt_greets_by_nairobi_time():
    from app.agent.prompt import _nairobi_daypart
    assert _nairobi_daypart() in ("morning", "afternoon", "evening", "late night")
    p = build_system_prompt(currency="KES")
    # The clock lives in the per-conversation tail now (it changed five times
    # a day and re-wrote the whole shared block into the fleet cache each
    # time); the shared block tells the writer where to read it.
    from app.agent.prompt import customer_context
    assert "in Nairobi right now" not in p and "Greet ONCE" in p
    assert "THE CLOCK" in p and "THIS CUSTOMER" in p
    assert "in Nairobi right now" in customer_context("", "", clock=True)


def test_search_catalog_any_token_fallback(monkeypatch):
    """'clerical shirt' matched nothing all-tokens (eval finding) — the fallback
    returns any-token candidates, best matches first, instead of a dead end."""
    from app.agent.tools import _search_catalog, ToolContext

    async def fake_catalog(db, redis):
        return [
            {"name": "White Shirt - Normal", "sku": "S1", "price": 2500, "price_usd": 25,
             "category": "Clergy Vestments", "in_stock": True},
            {"name": "Cassock", "sku": "C1", "price": 12000, "price_usd": 120,
             "category": "Vestments", "product_type": "variable", "is_producible": True},
        ]

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    ctx = ToolContext(db=None, redis=None, wa_id="254700", currency="KES")

    out = asyncio.run(_search_catalog({"query": "clerical shirt"}, ctx))
    assert [r["name"] for r in out["results"]] == ["White Shirt - Normal"]   # fallback hit

    out2 = asyncio.run(_search_catalog({"query": "cassock set"}, ctx))
    assert [r["name"] for r in out2["results"]] == ["Cassock"]

    out3 = asyncio.run(_search_catalog({"query": "thurible"}, ctx))          # truly absent
    assert out3["count"] == 0


def test_search_catalog_currency_override_for_declared_kenyan(monkeypatch):
    """A Messenger customer (channel default USD) who says "Kenyan money plz" gets
    our NATIVE KES prices via search_catalog(currency="KES") — never a conversion,
    and never the "what item were you asking about?" dead end."""
    from app.agent import tools
    from app.agent.tools import _search_catalog, ToolContext

    async def fake_catalog(db, redis):
        return [{"name": "Clerical Shirt", "sku": "CS1", "price": 3100, "price_usd": 31,
                 "category": "shirts", "product_type": "simple", "in_stock": True}]

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    meta_ctx = ToolContext(db=None, redis=None, wa_id="PSID", currency="USD", channel="messenger")

    default = asyncio.run(_search_catalog({"query": "shirt"}, meta_ctx))["results"][0]
    assert default["price"] == 31 and default["currency"] == "USD"     # channel default

    kes = asyncio.run(_search_catalog({"query": "shirt", "currency": "KES"}, meta_ctx))["results"][0]
    assert kes["price"] == 3100 and kes["currency"] == "KES"           # native KES, not USD*rate
    # The proof switches the WHOLE turn (2026-09-26): the cart, the quotation
    # and the order that follow in the same turn speak KES too, not the
    # channel's default.
    assert meta_ctx.currency == "KES"


def test_crm_country_falls_back_to_phone_prefix():
    """A contact with a phone but no stored country (e.g. a Nigerian Messenger
    contact captured before country-derivation shipped) shows the country derived
    from the +234 prefix — retroactive, no backfill."""
    from app.routers.crm import _country_fields
    from types import SimpleNamespace
    u = SimpleNamespace(country_iso=None, country=None, flag_url=None, location=None)
    out = _country_fields(u, {}, "+2349166071007")     # Nigeria
    assert out["country_iso"] == "NG" and out["country"] == "Nigeria"
    assert out["flag_url"].endswith("/ng.svg")

    # Stored country always wins over the phone guess.
    u2 = SimpleNamespace(country_iso="KE", country="Kenya",
                         flag_url="https://flagcdn.com/ke.svg", location=None)
    assert _country_fields(u2, {}, "+2349166071007")["country_iso"] == "KE"

    # No phone, no stored country → location text is the last resort.
    u3 = SimpleNamespace(country_iso=None, country=None, flag_url=None,
                         location="Ekeremor, Bayelsa State, Nigeria")
    assert _country_fields(u3, {}, None)["country_iso"] == "NG"


def test_mukuru_is_only_offered_in_its_send_markets():
    """Mukuru takes senders in specific markets (ZA, UK, ZW, ZM, MW, BW, LS,
    UG, RW, KE). Elsewhere the agent must not name it — a customer in Addis
    or Dallas cannot walk into a Mukuru agent, and naming it stalls the sale.
    Unknown country keeps the full menu: unknown is not "does not work"."""
    za = build_system_prompt(currency="USD", country_iso="ZA")
    assert "Mukuru" in za

    uk = build_system_prompt(currency="USD", country_iso="GB")
    assert "Mukuru" in uk

    et = build_system_prompt(currency="USD", country_iso="ET")
    assert "Mukuru" not in et
    assert "Western Union or MoneyGram" in et            # the universal rails remain

    us = build_system_prompt(currency="USD", country_iso="US")
    assert "Mukuru" not in us

    unknown = build_system_prompt(currency="USD")
    assert "Mukuru" in unknown


def test_the_order_link_rule_is_in_the_prompt():
    """The agent must never call a product or tap-to-order link "your order
    link" — that is what a real customer was handed before this rule."""
    p = build_system_prompt(currency="KES")
    assert "YOUR ORDER LINK" in p
    assert "order_url" in p
    assert "never improvise a link" in p.lower() or "never improvise" in p.lower()
