"""Cross-channel bridge: a WhatsApp arrival carrying a wa.me deep-link `ref`
links back to the social contact that generated it (and attributes the source).
"""
import asyncio
import json
from types import SimpleNamespace

from app.services import identity as idm


def test_waref_regex_extracts_ref():
    assert idm._WAREF_RE.search("I'd like a cassock. (ref 9F2A7C)").group(1) == "9F2A7C"
    assert idm._WAREF_RE.search("order ref: ABC123 please").group(1).upper() == "ABC123"
    assert idm._WAREF_RE.search("no reference here") is None
    assert idm._WAREF_RE.search("referral program") is None   # 'ref' inside a word ≠ a token


class _FakeRedis:
    def __init__(self, store=None):
        self.store = store or {}
        self.deleted = []

    async def get(self, k):
        return self.store.get(k)

    async def delete(self, k):
        self.deleted.append(k)
        self.store.pop(k, None)


def test_reconcile_noops_without_ref_or_redis():
    run = asyncio.run
    assert run(idm.reconcile_waref(None, None, "254700", "hello")) is False        # no redis
    assert run(idm.reconcile_waref(None, _FakeRedis(), "254700", "no ref")) is False  # no token
    # token present but redis has no such ref → no-op
    assert run(idm.reconcile_waref(None, _FakeRedis(), "254700", "(ref 9F2A7C)")) is False


def test_reconcile_merges_social_into_phone_and_consumes(monkeypatch):
    redis = _FakeRedis({"waref:9F2A7C": json.dumps({"channel": "messenger",
                                                    "external_id": "PSID1"})})
    social = SimpleNamespace(person_id="social-p", raw_profile={"source_post": "POST9"})

    async def fake_select(db, channel, ext):
        return social if (channel, ext) == ("messenger", "PSID1") else None

    async def fake_resolve(db, wa_id, **kw):
        return "wa-p"

    merged = {}

    async def fake_merge(db, primary_person_id, secondary_person_id, **kw):
        merged["primary"], merged["secondary"] = primary_person_id, secondary_person_id

    class _FakeDB:
        async def get(self, model, pid):
            return SimpleNamespace(state={})

        async def commit(self):
            pass

        async def rollback(self):
            pass

    monkeypatch.setattr(idm, "_select_identity", fake_select)
    monkeypatch.setattr(idm, "resolve_person_id_for_wa_id", fake_resolve)
    monkeypatch.setattr("app.services.merge.merge_persons", fake_merge)

    ok = asyncio.run(idm.reconcile_waref(_FakeDB(), redis, "254700", "order it (ref 9F2A7C)"))
    assert ok is True
    assert merged == {"primary": "wa-p", "secondary": "social-p"}   # phone person stays primary
    assert "waref:9F2A7C" in redis.deleted                          # one-shot: ref consumed


# ── The ref carries a real CART, not order details typed into a message ───────

_LINE = {"hub_product_id": 85, "name": "Thurible (L / GOLD)", "sku": "COM-T-001-L-GOL",
         "qty": 1, "unit_price": 15000.0, "made_to_order": False}


def test_build_cart_from_ref_seeds_empty_cart(monkeypatch):
    saved = {}

    async def fake_get(db, wa_id):
        return {"items": []}

    async def fake_save(db, wa_id, cart):
        saved["wa_id"], saved["cart"] = wa_id, cart
        return cart

    import app.agent.cart as cartmod
    monkeypatch.setattr(cartmod, "get_cart", fake_get)
    monkeypatch.setattr(cartmod, "save_cart", fake_save)

    ok = asyncio.run(idm._build_cart_from_ref(None, "254700", [_LINE]))
    assert ok is True
    assert saved["cart"]["items"] == [_LINE]       # real hub line, variant SKU + hub price


def test_build_cart_from_ref_never_clobbers_an_existing_cart(monkeypatch):
    async def fake_get(db, wa_id):
        return {"items": [{"name": "already shopping"}]}

    async def fake_save(db, wa_id, cart):
        raise AssertionError("must not overwrite a cart the customer started")

    import app.agent.cart as cartmod
    monkeypatch.setattr(cartmod, "get_cart", fake_get)
    monkeypatch.setattr(cartmod, "save_cart", fake_save)

    assert asyncio.run(idm._build_cart_from_ref(None, "254700", [_LINE])) is False
    assert asyncio.run(idm._build_cart_from_ref(None, "254700", [])) is False   # nothing to seed


def test_checkout_link_without_private_selection_is_navigation(monkeypatch):
    """A product name alone is navigation, not evidence of a selected cart."""
    from app.core.config import settings
    from app.agent import tools
    from app.agent.tools import _whatsapp_checkout_link
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "+254700111222", raising=False)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)

    async def fake_catalog(db, redis):
        return [{"hub_product_id": 85, "name": "Thurible", "sku": "COM-T-001",
                 "price": 12000, "product_type": "variable", "is_producible": False,
                 "variants": [{"variant_id": 102, "sku": "COM-T-001-L-GOL",
                               "name": "L / GOLD", "price_kes": 15000.0,
                               "prices": {"KES": 15000.0}}]}]

    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)
    # No cart yet → the link resolves the named item into a real line.
    async def empty_cart(db, wa_id, channel="whatsapp"): return {"items": []}
    monkeypatch.setattr(tools.cartmod, "get_cart", empty_cart)

    class _R:
        def __init__(self): self.saved = {}
        async def set(self, k, v, ex=None): self.saved[k] = v

    r = _R()
    ctx = tools.ToolContext(db=None, redis=r, wa_id="PSID1", channel="messenger",
                            currency="USD", usd_rate=100)
    out = asyncio.run(_whatsapp_checkout_link({"product": "COM-T-001-L-GOL"}, ctx))
    assert out["cart_prepared"] is False
    payload = json.loads(r.saved[f"waref:{out['ref']}"])
    assert payload["scope"] == "product_navigation"
    assert "items" not in payload and "external_id" not in payload


def test_checkout_link_carries_the_whole_cart_not_just_one_item(monkeypatch):
    """When the customer already built a multi-item cart, the fallback link must
    carry ALL of it — dropping the rest would lose part of their order."""
    from app.core.config import settings
    from app.agent import tools
    from app.agent.tools import _whatsapp_checkout_link
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "+254700111222", raising=False)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)

    full_cart = {"items": [
        {"hub_product_id": 85, "sku": "TH", "name": "Thurible", "qty": 1, "unit_price": 12000},
        {"hub_product_id": 60, "sku": "ST", "name": "Stole", "qty": 2, "unit_price": 2500},
    ]}
    async def cart_with_items(db, wa_id, channel="whatsapp"): return full_cart
    async def fake_catalog(*a, **k):
        return [{"hub_product_id": i, "name": name, "sku": sku, "price": price,
                 "prices": {"KES": price}, "in_stock": True, "availability_qty": 10}
                for i, name, sku, price in ((85, "Thurible", "TH", 12000), (60, "Stole", "ST", 2500))]
    monkeypatch.setattr(tools.cartmod, "get_cart", cart_with_items)
    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)

    class _R:
        def __init__(self): self.saved = {}
        async def set(self, k, v, ex=None): self.saved[k] = v

    r = _R()
    ctx = tools.ToolContext(db=None, redis=r, wa_id="PSID1", channel="messenger")
    out = asyncio.run(_whatsapp_checkout_link({"product": "Thurible"}, ctx))
    items = json.loads(r.saved[f"waref:{out['ref']}"])["items"]
    assert {i["name"] for i in items} == {"Thurible", "Stole"}   # the WHOLE cart


def test_scoped_ref_requires_existing_identity(monkeypatch):
    from unittest.mock import AsyncMock

    seed = AsyncMock(return_value=True)
    lookup = AsyncMock(return_value=SimpleNamespace(person_id="linked"))
    resolve = AsyncMock(return_value="other")
    monkeypatch.setattr(idm, "_build_cart_from_ref", seed)
    monkeypatch.setattr(idm, "_select_identity", lookup)
    monkeypatch.setattr(idm, "resolve_person_id_for_wa_id", resolve)
    payload = {"channel": "messenger", "external_id": "fictional", "items": [_LINE]}
    for scope in ("product_navigation", "selected_offer"):
        r = _FakeRedis({"waref:9F2A7C": json.dumps(dict(payload, scope=scope))})
        assert asyncio.run(idm.reconcile_waref(None, r, "fictional-wa", "ref 9F2A7C")) is False
        assert not r.deleted
        seed.assert_not_awaited()
    resolve.return_value = "linked"
    assert asyncio.run(idm.reconcile_waref(None, r, "fictional-wa", "ref 9F2A7C")) is False
    seed.assert_awaited_once_with(None, "fictional-wa", [_LINE])
    assert r.deleted == ["waref:9F2A7C"]
