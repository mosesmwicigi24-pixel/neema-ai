"""Fictional customer turns and transport payloads; no provider or Hub calls."""
import asyncio
import json
from types import SimpleNamespace

import app.main  # noqa: F401
from app.agent import review, runtime
from app.routers.meta_webhook import _current_referral
from app.services import active_product as active, private_reply_choices as choices


CASSOCK = {"name": "Black Cassock", "slug": "cassock", "hub_product_id": 101, "sku": "C-01"}
TRAY = {"name": "Silver Communion Tray", "slug": "silver-tray", "hub_product_id": 202, "sku": "T-01"}
GOLD = {"name": "Golden Communion Tray", "slug": "gold-tray", "hub_product_id": 203, "sku": "T-02"}
SHIRT = {"name": "Clergy Shirt", "slug": "shirt", "hub_product_id": 300, "sku": "S", "variants": [
    {"label": "Small", "sku": "S-S", "variant_id": 301, "attributes": {"size": "Small"}, "price_kes": 1200},
    {"label": "Large", "sku": "S-L", "variant_id": 302, "attributes": {"size": "Large"}, "price_kes": 1700},
]}


class Redis:
    def __init__(self):
        self.store = {}
        self.ttl = {}

    async def get(self, key):
        return self.store.get(key)

    async def set(self, key, value, ex=None, **kwargs):
        self.store[key] = value
        self.ttl[key] = ex
        return True

    async def lrange(self, key, start, end):
        return self.store.get(key, [])

    async def delete(self, key):
        self.store.pop(key, None)


def test_active_product_overrides_old_post_in_followup_and_rewrite():
    first = active.from_catalogue(CASSOCK, source="current_referral")
    switch = active.resolve_turn("I would like the Silver Communion Tray", first)
    assert not switch.get("slug") and switch["kinds"] == ["tray"]
    selected = active.after_reply(switch, "I would like the Silver Communion Tray", "About the tray", [TRAY, GOLD], [])
    assert selected["product_id"] == 202
    assert selected["slug"] == TRAY["slug"]
    question = "KSh or TSh?"
    correct = "The Silver Communion Tray is KES 10,000."
    wrong = "The Black Cassock is KES 10,000."
    assert review.context_issues(question, correct, [CASSOCK, TRAY], post_product=CASSOCK["name"])[0]["hard"]
    assert not review.context_issues(question, correct, [CASSOCK, TRAY], post_product=CASSOCK["name"], active_subject=selected)
    assert review.context_issues(question, wrong, [CASSOCK, TRAY], active_subject=selected)[0]["hard"]
    rewrite = review.rewrite_block(["wrong item"], wrong, [CASSOCK, TRAY], "KES", [], mode="dm",
                                   post_product=CASSOCK["name"], active_subject=selected)
    assert "CURRENT SUBJECT: Silver Communion Tray" in rewrite and "THE POST'S PRODUCT" not in rewrite


def test_ambiguous_choices_are_not_selection_and_new_photo_clears_old_focus():
    unresolved = active.resolve_turn("Which trays do you have?", {})
    after = active.after_reply(unresolved, "Which trays do you have?", "Silver Communion Tray and Golden Communion Tray", [TRAY, GOLD], [])
    assert not after.get("slug")
    previous = active.from_catalogue(CASSOCK, source="explicit_name")
    photo = active.resolve_turn("this one", previous, has_photo=True)
    assert photo["source"] == "unresolved_photo" and not photo.get("slug")
    result = active.after_reply(photo, "this one", "This is the Silver Communion Tray", [TRAY], [], has_photo=True)
    assert result["slug"] == TRAY["slug"]


def test_variant_exact_choice_is_retained_without_guessing_sibling():
    chosen = active.from_catalogue(SHIRT, source="current_referral", variant=SHIRT["variants"][0])
    assert chosen["variant_id"] == 301 and chosen["variant_sku"] == "S-S"
    after = active.after_reply(chosen, "How much?", "Clergy Shirt", [SHIRT], [{"tool": "search_catalog", "out": {
        "selected_variant": {"product_id": 300, "variant_id": 302, "sku": "S-L"}}}])
    assert after["variant_id"] == 301
    change = active.resolve_turn("Large please", chosen)
    assert change["slug"] == "shirt" and change["variant_unselected"] and not change.get("variant_id")
    updated = active.after_reply(change, "Large please", "Clergy Shirt", [SHIRT], [])
    assert updated["variant_id"] == 302
    ambiguous = active.after_reply({}, "Clergy Shirt", "Clergy Shirt", [SHIRT], [])
    assert ambiguous["variant_unselected"] and not ambiguous.get("variant_id")


def test_product_pointer_channel_scope_revision_and_ttl():
    r = Redis()
    state = active.from_catalogue(TRAY, source="explicit_name")
    asyncio.run(active.remember(r, "messenger", "fictional", state))
    asyncio.run(active.remember(r, "website", "fictional", active.from_catalogue(GOLD, source="website_page")))
    assert asyncio.run(active.recall(r, "messenger", "fictional"))["revision"]
    assert asyncio.run(active.recall(r, "website", "fictional"))["slug"] == GOLD["slug"]
    assert not asyncio.run(active.recall(r, "whatsapp", "fictional"))
    assert sorted(r.ttl.values()) == [86400, 7 * 86400]


def test_private_quote_switch_clears_options_without_purchase_acceptance():
    offer = {"page_id": "p", "options": [{"name": CASSOCK["name"], "slug": CASSOCK["slug"]}]}
    facts = {}
    assert choices.context_for_turn({choices.KEY: offer}, "p", "What is the price of communion trays?", facts) == (None, None)
    assert not facts
    result, selected = choices.context_for_turn({choices.KEY: offer}, "p", "How much is the Black Cassock?", facts)
    assert result is offer and selected is None


def test_meta_burst_retains_photos_and_ids(monkeypatch):
    r = Redis()
    mon = "fictional"
    r.store[runtime._meta_tok_key("messenger", mon)] = 3
    r.store[runtime._meta_buf_key("messenger", mon)] = [
        json.dumps({"id": str(i), "text": text, "media": {"type": "image", "url": url}})
        for i, text, url in [(1, "these two", "https://example.test/a"), (2, "prices?", "https://example.test/b"),
                             (3, "", "https://example.test/a")]]
    monkeypatch.setattr(runtime.settings, "turn_photos_max", 4)
    text, media, ids = asyncio.run(runtime._meta_drain(r, "messenger", mon, 3))
    assert text == "these two\nprices?" and ids == ["1", "2", "3"]
    assert [media["url"], media["more"][0]["url"]] == ["https://example.test/a", "https://example.test/b"]


def test_public_navigation_tokens_have_no_identity_or_cart(monkeypatch):
    from app.agent import tools
    monkeypatch.setattr(tools, "_product_url", lambda slug: f"https://example.test/product/{slug}")
    r = Redis()
    url = asyncio.run(runtime._storefront_product_link(r, "facebook", "fictional", TRAY))
    token = url.rsplit("=", 1)[1]
    data = json.loads(r.store[f"waref:{token}"])
    assert data["scope"] == "product_navigation" and data["product_slug"] == TRAY["slug"]
    assert "external_id" not in data and "items" not in data


def test_private_selection_requires_a_verified_line(monkeypatch):
    from app import database
    from app.agent import tools
    class Session:
        async def __aenter__(self):
            return object()

        async def __aexit__(self, *args):
            return None

    async def line(identity, ctx):
        return [{"hub_product_id": 202, "sku": "T-01", "qty": 1}] if identity["slug"] == "silver-tray" else []

    monkeypatch.setattr(database, "AsyncSessionLocal", Session)
    monkeypatch.setattr(tools, "_product_url", lambda slug: f"https://example.test/product/{slug}")
    monkeypatch.setattr(tools, "verified_cart_items", line)
    r = Redis()
    url = asyncio.run(runtime._storefront_product_link(r, "messenger", "fictional", TRAY, selected=True))
    offer = json.loads(r.store[f"waref:{url.rsplit('=', 1)[1]}"])
    assert offer["scope"] == "selected_offer" and offer["external_id"] == "fictional" and offer["items"][0]["sku"] == "T-01"
    url = asyncio.run(runtime._storefront_product_link(r, "messenger", "fictional", SHIRT, selected=True))
    unresolved = json.loads(r.store[f"waref:{url.rsplit('=', 1)[1]}"])
    assert unresolved["scope"] == "product_navigation" and "external_id" not in unresolved


def test_exact_price_lane_across_whatsapp_messenger_and_website(monkeypatch):
    from app.agent.tools import ToolContext
    from app.services import promotions

    async def no_offer(*args):
        return None

    class DB:
        async def execute(self, *args):
            return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: None))

    live = {**CASSOCK, "price_kes": 12000, "price": 12000, "in_stock": True}

    async def lookup(name, args, ctx):
        assert name == "search_catalog" and args["query"] == "C-01" and ctx.read_only
        ctx.seen_products.append(live)
        return {"results": [{"name": live["name"], "product_id": 101,
                             "price": 12000 if ctx.currency == "KES" else 120}], "currency": ctx.currency}

    monkeypatch.setattr(promotions, "granted_promise", no_offer)
    monkeypatch.setattr(runtime, "run_tool", lookup)
    state = active.from_catalogue(live, source="explicit_name")
    for channel, key, currency, phrase, expected in [
        ("whatsapp", "fictional-wa", "KES", "bei gani?", "KES 12,000"),
        ("messenger", "fictional-meta", "USD", "How much?", "$120"),
        ("whatsapp", "web_fictional", "KES", "Price?", "KES 12,000"),
    ]:
        ctx = ToolContext(db=DB(), redis=Redis(), wa_id=key, channel=channel, currency=currency, usd_rate=100)
        answer, evidence, row = asyncio.run(runtime._deterministic_price_reply(ctx, state, phrase))
        assert expected in answer and row["hub_product_id"] == 101
        assert evidence["input"]["by"] == "deterministic_price" and ctx.seen_products == []
        assert runtime._bare_private_price(phrase)
    assert not runtime._bare_private_price("Can I order it?") and not runtime._bare_private_price("How much for delivery?")
    live["in_stock"] = False
    assert asyncio.run(runtime._deterministic_price_reply(ctx, state, "Price?")) is None


def test_referral_payload_separate_from_identity_and_localized_suffixes():
    ref = _current_referral({"source": "ADS", "ad_id": "123", "ref": "transport secret",
                             "ads_context_data": {"ad_title": "Tray advert"}}, "456")
    assert ref == {"source": "ADS", "ad_id": "123", "headline": "Tray advert", "page_id": "456"}
    msg = runtime._dm_text("Voici votre prix.", "https://example.test/item", "x", ask_contact=True, language="fr")
    assert "Commander ici" in msg and "WhatsApp" in msg and "Order here" not in msg
    assert "Peça aqui" in runtime._dm_text("Temos duas opções.", "https://example.test/item", "x", language="pt")
    assert "only when no stronger location or" in runtime._meta_addendum("USD")


def test_registered_variant_never_inherits_parent_and_uses_actual_market():
    from app.core import money
    parent = {**SHIRT, "price_kes": 12000, "price_usd": 120, "prices": {"ZMW": 2400}}
    variant = {"variant_id": 301, "sku": "S-S", "label": "Small", "prices": {"ZMW": 315}}
    focused = runtime._exact_post_variant(parent, variant)
    assert focused["variant_sku"] == "S-S" and focused.get("price_kes") is None
    assert runtime._post_row_context(focused, "USD") == ""
    assert money.fmt(315, "ZMW") in runtime._post_row_context(focused, "ZMW")


def test_runtime_usage_trace_is_wired_for_private_and_staff_workflows():
    import inspect
    from app.agent.usage_attribution import ledger_labels
    assert hasattr(runtime.run_turn, "__wrapped__")
    source = inspect.getsource(runtime.run_turn)
    assert "ledger_labels(channel, key" in source and "workflow=_workflow" in source
    assert ledger_labels("whatsapp", "web_fictional") == ("web", "tier2-agent")
    assert ledger_labels("messenger", "fictional", read_only=True, purpose="copilot") == ("copilot:messenger", "tier2-assist")
