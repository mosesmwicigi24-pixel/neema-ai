"""Exercise the optional price lane through the real shared turn and rules gate."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from app.agent import runtime
from app.agent.llm import FakeLLM
from app.services import active_product, promotions
from test_catalog_runtime_transport import _DB


@pytest.mark.parametrize("channel,key", [("whatsapp", "254700000001"),
                                        ("messenger", "fictional-page-user"),
                                        ("whatsapp", "web_fictional")])
def test_exact_current_price_through_shared_turn_without_paid_writer(monkeypatch, channel, key):
    from app.agent import cart

    row = {"name": "Silver Communion Tray", "slug": "fixture-silver-tray", "sku": "FIX-TR", "hub_product_id": 101,
           "price": 12000, "prices": {"KES": 12000}, "in_stock": True}
    focus = active_product.from_catalogue(row, source="explicit_name")
    monkeypatch.setattr(runtime.settings, "tier2_intent_lanes", True)
    monkeypatch.setattr(active_product, "recall", AsyncMock(return_value=focus))
    monkeypatch.setattr(active_product, "remember", AsyncMock())
    monkeypatch.setattr(promotions, "granted_promise", AsyncMock(return_value=None))
    monkeypatch.setattr(promotions, "campaign_now", AsyncMock(return_value=None))
    monkeypatch.setattr(cart, "get_cart", AsyncMock(return_value={"items": []}))
    monkeypatch.setattr("app.core.hub_client.fetch_hub_catalog", AsyncMock(return_value=[]))

    async def lookup(name, args, ctx):
        assert name == "search_catalog" and args["query"] == "FIX-TR" and ctx.read_only
        from app.core.hub_client import catalog_price
        ctx.seen_products.append(row)
        return {"results": [{"name": row["name"], "sku": row["sku"], "product_id": 101,
                             "price": catalog_price(row, ctx.currency), "currency": ctx.currency}],
                "currency": ctx.currency, "count": 1}

    monkeypatch.setattr(runtime, "run_tool", lookup)
    llm = FakeLLM([])
    llm.complete = AsyncMock(side_effect=AssertionError("The writer should not be called for the verified exact answer"))
    facts = {}
    reply = asyncio.run(runtime.run_turn(_DB(), None, key, "How much?", llm,
                                        channel=channel, turn_facts=facts))
    assert "Silver Communion Tray" in reply
    assert "12,000" in reply or "$120" in reply
    assert facts["intent_lane"] == "verified_exact_price"
    llm.complete.assert_not_awaited()
