"""Deterministic contract checks using fictional Hub rows; no model calls."""
import asyncio

import pytest

import app.main  # noqa: F401
from app.agent import review, tools
from app.core import catalog_metadata, companions, hub_client, synonyms
from app.services import messaging, promotions, quote_followup


def row(i, name, price, **metadata):
    return {
        "hub_product_id": i, "sku": f"TEST-{i}", "slug": f"fixture-{i}",
        "name": name, "price": price, "price_kes": price,
        "prices": {"KES": price}, "category": "Fixture catalogue",
        "catalog_metadata": metadata, "description": "", "variants": [],
    }


def catalog():
    return [
        row(1, "Plastic Communion Cups", 10, family_key="cups", family_name="Cups", selling_unit="piece", units_per_sale=1),
        row(2, "Silver Communion Cups", 100, family_key="cups", family_name="Cups", selling_unit="piece", units_per_sale=1),
        row(3, "Small Golden Communion Cups", 150, family_key="cups", family_name="Cups", selling_unit="piece", units_per_sale=1),
        row(4, "Ceramic Communion Cups", 175, family_key="cups", family_name="Cups", selling_unit="piece", units_per_sale=1),
        row(5, "Tray with Cups", 12000, family_key="trays", family_name="Trays"),
    ]


def test_new_product_included_dynamic_family_and_exact_quantity(monkeypatch):
    rows = catalog()

    async def get_catalog(*_):
        return rows

    async def no_campaign(*_):
        return None

    monkeypatch.setattr(messaging, "catalog_items", get_catalog)
    monkeypatch.setattr(promotions, "campaign_now", no_campaign)
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", currency="USD", read_only=True,
                            customer_words=("We need not less than 1,000pcs of cups",))
    out = asyncio.run(tools._search_catalog({"query": "Cups"}, ctx))
    assert [r["product_id"] for r in out["results"]] == [1, 2, 3, 4]
    assert [r["line_total"] for r in out["results"]] == [100, 1000, 1500, 1750]
    assert all(r["quantity"] == 1000 and r["comparison_option"] for r in out["results"])
    assert "selection" in out["quotation_note"]
    assert ctx.comparison_pending
    assert "Confirm which option" in asyncio.run(tools._update_cart({"action": "add"}, ctx))["error"]
    assert "selected option" in asyncio.run(tools._prepare_quotation({}, ctx))["error"]
    quote = quote_followup.extract_quote([{"tool": "search_catalog", "out": out}],
                                         "Small Golden Communion Cups, 1,000 × $1.50 each = $1,500 total.")
    assert len(quote) == 1 and quote[0]["quantity"] == 1000 and quote[0]["comparison_option"]
    rows[3]["name"] = "Decorative Ceramic Cups"
    rows[3]["price"] = rows[3]["price_kes"] = 250
    rows[3]["prices"]["KES"] = 250
    assert asyncio.run(tools._search_catalog({"query": "Cups"}, ctx))["results"][-1]["line_total"] == 2500


def test_pack_sizes_and_ambiguous_counts():
    pack = row(1, "Fixture Pack", 500, selling_unit="pack", units_per_sale=50)
    assert catalog_metadata.quantity_terms(pack, 5, (1000, "pieces"))["line_total"] == 100
    assert "line_total" not in catalog_metadata.quantity_terms(pack, 5, (1001, "pieces"))
    assert "line_total" not in catalog_metadata.quantity_terms(row(2, "Unknown", 1), 1, (1000, "pieces"))
    assert review.quantities("1,000pcs of 10ml cups") == [1000]
    assert catalog_metadata.requested_quantity(("1000pcs and 200pcs",), catalog()) is None
    assert catalog_metadata.requested_quantity(("My budget is USD 1000 cups",), catalog()) is None


def test_dynamic_relationships_and_references():
    base = row(10, "New Fixture", 100, related_products=[{"product_id": 11, "relationship": "companion"},
                                                        {"product_id": 99, "relationship": "companion"}])
    companion = row(11, "New Accessory", 200)
    kit = row(12, "New Kit", 500, included_items=[{"product_id": 10, "quantity": 2}])
    all_rows = [base, companion, kit]
    assert companions.goes_with(base, all_rows) == [companion]
    assert companions.part_of_set(base, all_rows) == kit
    assert companions.pieces_priced(kit, all_rows)[0]["quantity"] == 2
    assert companions.goes_with(base, [base, kit]) == []


def test_aliases_and_deletion_come_from_hub():
    one = dict(row(1, "New title", 500), aliases=["customer terminology"])
    two = dict(row(2, "Other title", 600), aliases=["customer terminology"])
    assert synonyms.canonical("customer terminology", [one]) == "New title"
    assert synonyms.canonical("customer terminology", [one, two]) == "customer terminology"
    assert synonyms.canonical("customer terminology", []) == "customer terminology"
    assert hub_client.resolve_hub_line({"name": "New title", "hub_product_id": 1}, [two]) is None
    assert hub_client.resolve_hub_line({"name": "New title", "price": 50}, [dict(one, price=0)]) is None


def test_hub_outage_does_not_read_local_catalogue(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "catalog_source", "local")
    monkeypatch.setattr(settings, "environment", "production")

    async def unavailable(_):
        raise RuntimeError("fictional outage")

    monkeypatch.setattr(hub_client, "fetch_hub_catalog", unavailable)
    assert asyncio.run(messaging.catalog_items(None, None)) == []


def test_quote_alternatives_do_not_become_a_combined_followup():
    quote = [
        {"name": "New Cup", "price": 1.5, "currency": "USD", "quantity": 1000, "comparison_option": True},
        {"name": "Other Cup", "price": 2, "currency": "USD", "quantity": 1000, "comparison_option": True},
    ]
    text = quote_followup.compose(quote)
    assert "$1,500" in text and "$2,000" in text
    assert "Which" in text
    assert "reserve them" not in text
