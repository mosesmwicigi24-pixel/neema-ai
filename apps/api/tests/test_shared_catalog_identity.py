"""Fictional shared catalogue scenarios for strict identity and pricing."""
import asyncio

from app.agent import tools
from app.agent.catalog_projection import exact_selection
from app.core import hub_client
from app.services import post_catalog, product_records


def _catalog():
    silver = {"variant_id": 101, "sku": "TR-S", "name": "Silver",
              "price_kes": 12000, "prices": {"KES": 12000, "USD": 170, "ZMW": 2100},
              "in_stock": True, "available_qty": 3}
    gold = {"variant_id": 102, "sku": "TR-G", "name": "Gold",
            "price_kes": 14000, "prices": {"KES": 14000, "USD": 190, "ZMW": 2700},
            "in_stock": False, "available_qty": 0}
    tray = {"hub_product_id": 1, "sku": "TR", "slug": "tray", "name": "Tray",
            "price": 10000, "prices": {"KES": 10000, "USD": 200, "ZMW": 2200},
            "product_type": "variable", "variants": [silver, gold], "in_stock": True}
    kettle = {"hub_product_id": 2, "sku": "KT", "slug": "kettle", "name": "Kettle",
              "price": 2500, "prices": {"KES": 2500, "USD": 45, "ZMW": 650},
              "product_type": "simple", "variants": [], "in_stock": True}
    return [tray, kettle]


def test_all_stable_product_and_variant_keys_must_agree():
    catalogue = _catalog()
    row, variant = hub_client.resolve_catalog_identity(
        catalogue, product_id="1", slug="tray", sku="TR", variant_id="101", variant_sku="TR-S")
    assert row is catalogue[0] and variant is row["variants"][0]
    for args in (
        {"product_id": 2, "variant_sku": "TR-S"},
        {"product_id": 1, "variant_id": 101, "variant_sku": "TR-G"},
        {"product_id": 99, "slug": "tray", "name": "Tray"},
        {"product_id": 1, "slug": "kettle"},
        {"product_id": 1, "variant_id": 999},
        {"product_id": 1, "require_variant": True},
    ):
        assert hub_client.resolve_catalog_identity(catalogue, **args) == (None, None)
    assert hub_client.resolve_hub_line(
        {"hub_product_id": 2, "sku": "TR-S"}, catalogue) is None
    assert hub_client.resolve_hub_line(
        {"hub_product_id": 1, "variant_id": 101, "sku": "TR-G"}, catalogue) is None


def test_current_variant_resolves_by_sku_and_never_borrows_parent_price():
    catalogue = _catalog()
    product, selected, error = exact_selection(catalogue, "Tray", "TR-S")
    assert error is None and selected["sku"] == "TR-S"
    assert hub_client.catalog_price(selected, "USD") == 120
    assert hub_client.catalog_price(selected, "ZMW") == 2100
    assert hub_client.catalog_price(product, "ZMW") == 2200
    assert hub_client.catalog_price({"variant_id": 103, "sku": "TR-B"}, "USD") is None
    assert hub_client.catalog_price({"price_kes": 0.4}, "USD") == .01
    assert hub_client.catalog_price({"prices": {"USD": 8}}, "USD") == 8
    assert hub_client.catalog_price({"price": 100, "catalogue_stale": True}, "KES") is None


def test_source_identity_retains_exact_variant_and_rejects_stale_conflicts():
    catalogue = _catalog()
    source = {"source": "publisher", "confidence": 1, "name": "Tray", "slug": "tray",
              "hub_product_id": 1, "variant_id": 102, "variant_sku": "TR-G"}
    assert post_catalog.source_platform("messenger") == "facebook"
    assert post_catalog.source_platform("instagram") == "instagram"
    row, variant = post_catalog.verified_post_rows(source, catalogue)
    assert variant["sku"] == "TR-G" and hub_client.catalog_stock(row, variant) is False
    assert post_catalog.verified_post_rows(dict(source, variant_id=101), catalogue) == (None, None)
    assert post_catalog.verified_post_rows(dict(source, confidence=.4), catalogue) == (None, None)
    catalogue[0]["catalogue_stale"] = True
    assert post_catalog.verified_post_rows(source, catalogue) == (None, None)


def test_product_record_prices_same_market_and_missing_variant_price():
    catalogue = _catalog()
    link = {"hub_product_id": 1, "slug": "tray", "product_name": "Tray",
            "variant_id": 101, "variant_sku": "TR-S", "variant_label": "Silver"}
    usd = product_records.current_terms(link, catalogue, campaigns=[], business={}, currency="USD")
    zmw = product_records.current_terms(link, catalogue, campaigns=[], business={}, currency="ZMW")
    assert usd["price"] == 120 and zmw["price"] == 2100
    catalogue[0]["variants"][0].pop("price_kes")
    catalogue[0]["variants"][0]["prices"] = {}
    unpriced = product_records.current_terms(link, catalogue, campaigns=[], business={}, currency="USD")
    assert unpriced["price"] is None
    simple_link = {"hub_product_id": 2, "slug": "kettle", "product_name": "Kettle",
                   "variant_sku": "KT"}
    simple = product_records.current_terms(simple_link, catalogue, campaigns=[], business={})
    assert simple["price"] == 2500


def test_variant_activity_is_not_stock_and_cart_binding_requires_selection(monkeypatch):
    mapped = hub_client._map_variant({"id": 101, "sku": "TR-S", "is_active": True})
    assert hub_client.catalog_stock({"hub_product_id": 1}, mapped) is None
    catalogue = _catalog()

    async def fake_catalog(*args):
        return catalogue

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional")
    assert asyncio.run(tools.verified_cart_items({"product_id": 1}, ctx)) == []
    assert asyncio.run(tools.verified_cart_items(
        {"product_id": 1, "variant_id": 102, "sku": "TR-G"}, ctx)) == []
    assert asyncio.run(tools.verified_cart_items(
        {"product_id": 1, "variant_id": 101, "sku": "TR-S"}, ctx, quantity=4)) == []
    chosen = asyncio.run(tools.verified_cart_items(
        {"product_id": 1, "variant_id": 101, "sku": "TR-S"}, ctx, quantity=2))
    assert chosen[0]["variant_id"] == 101 and chosen[0]["qty"] == 2
    assert chosen[0]["unit_price"] == 12000


def test_cart_currency_hydrates_exact_variant_for_older_cart(monkeypatch):
    catalogue = _catalog()

    async def fake_catalog(*args):
        return catalogue

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", currency="ZMW")
    cart = {"items": [{"hub_product_id": 1, "variant_id": 101, "sku": "TR-S",
                       "name": "Silver", "qty": 2, "unit_price": 12000}]}
    rows, total = asyncio.run(tools._cart_display(cart, ctx))
    assert rows[0]["unit_price"] == 2100
    assert total == 4200


def test_post_alias_cache_rejects_conflicting_and_wrong_page_records(monkeypatch):
    from types import SimpleNamespace

    class Results:
        def __init__(self, rows):
            self.rows = rows

        def scalars(self):
            return self

        def all(self):
            return self.rows

    class FakeDB:
        def __init__(self, responses):
            self.responses = iter(responses)

        async def execute(self, statement):
            return Results(next(self.responses))

    async def publication(db, pub, via):
        return pub

    monkeypatch.setattr(product_records, "_publication_record", publication)
    first = SimpleNamespace(account="111")
    second = SimpleNamespace(account="222")
    db = FakeDB([[first, second]])
    assert asyncio.run(product_records.by_post(db, "messenger", "111_333")) is None
    db = FakeDB([[], [second]])
    assert asyncio.run(product_records.by_post(db, "facebook", "111_333")) is None
    db = FakeDB([[], [first]])
    assert asyncio.run(product_records.by_post(db, "messenger", "111_333")) is first
    db = FakeDB([[first, second]])
    assert asyncio.run(product_records.by_url(db, "https://www.facebook.com/reel/333/")) is None


def test_checkout_handoff_navigation_never_contains_cart_or_identity(monkeypatch):
    import json

    class FakeRedis:
        async def set(self, key, value, ex=None):
            self.payload = json.loads(value)

    async def fake_cart(*args):
        return {"items": [{"hub_product_id": 2, "sku": "KT", "name": "Kettle", "qty": 1,
                           "unit_price": 2500}]}

    async def fake_catalog(*args):
        return _catalog()

    monkeypatch.setattr(tools.cartmod, "get_cart", fake_cart)
    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    monkeypatch.setattr(tools.settings, "whatsapp_handoff_number", "+254700000000")
    monkeypatch.setattr(tools.settings, "media_public_url", "https://fictional.example")
    redis = FakeRedis()
    ctx = tools.ToolContext(db=None, redis=redis, wa_id="fictional-psid", channel="messenger",
                            public_comment=True)
    result = asyncio.run(tools._whatsapp_checkout_link({"product": "Kettle"}, ctx))
    assert redis.payload["scope"] == "product_navigation"
    assert "external_id" not in redis.payload and "items" not in redis.payload
    assert result["cart_prepared"] is False
    ctx.public_comment = False
    unrelated = asyncio.run(tools._whatsapp_checkout_link({"product": "Tray"}, ctx))
    assert unrelated["cart_prepared"] is False and "items" not in redis.payload
    selected = asyncio.run(tools._whatsapp_checkout_link({"product": "Kettle"}, ctx))
    assert selected["cart_prepared"] is True
    assert redis.payload["scope"] == "selected_offer"
    assert redis.payload["external_id"] == "fictional-psid"
    assert redis.payload["items"][0]["hub_product_id"] == 2


def test_carousel_reporting_failure_cannot_trigger_duplicate_media(monkeypatch):
    from app.services import meta_send, media_convert

    calls = []

    async def img(url):
        return url

    async def page(channel, external):
        return "fictional-page"

    async def carousel(*args, **kwargs):
        calls.append("carousel")
        return "fictional-mid"

    async def fail_mirror(*args, **kwargs):
        raise RuntimeError("fictional persistence failure")

    async def media(*args, **kwargs):
        calls.append("fallback")
        return "fictional-fallback"

    monkeypatch.setattr(media_convert, "to_sendable_image", img)
    monkeypatch.setattr(meta_send, "page_of_contact", page)
    monkeypatch.setattr(meta_send, "send_meta_carousel", carousel)
    monkeypatch.setattr(meta_send, "send_meta_media", media)
    monkeypatch.setattr(tools, "_record_shared_media", fail_mirror)
    card = {"name": "Kettle", "price_text": "$25", "image": "https://fictional.example/a.jpg",
            "url": "https://fictional.example/kettle", "slug": "kettle"}
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", channel="messenger")
    # Even a reporting error outside the real best-effort recorder cannot cause
    # another provider send to retry an already accepted carousel.
    result = asyncio.run(tools._deliver_cards([card], [], ctx))
    assert result["delivery"] == "sent"
    assert calls == ["carousel"]
