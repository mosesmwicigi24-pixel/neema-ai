"""Model-free tests of the candidate catalogue projection with fictional data."""
import asyncio
import copy
import json

import pytest

import app.main  # noqa: F401
from app.agent import catalog_projection as projection, tools
from app.core.config import settings
from app.core.variants import variant_label
from app.services import messaging, promotions, quote_followup


def _product(index, name, price=3000, *, family="cassocks", variants=(), **metadata):
    return {"hub_product_id": index, "sku": f"FIX-{index}", "slug": f"fixture-{index}",
            "name": name, "price": price, "price_kes": price, "prices": {"KES": price},
            "category": "Fictional fixtures", "description": "Fictional garment, cotton.",
            "catalog_metadata": {"family_key": family, "family_name": family.title(),
                                 "family_aliases": ["cassock"] if family == "cassocks" else [], **metadata},
            "variants": list(variants)}


def _garments():
    rows = []
    for index in range(1, 9):
        name = f"Fictional Pattern {index} Cassock"
        variants = []
        for color in ("Black", "Red", "Blue"):
            for size in ("XS", "S", "M", "L"):
                i = len(variants)
                variants.append({"variant_id": index * 100 + i, "sku": f"FIX-{index}-{i}",
                                 "name": name, "attributes": {"Colour": color, "Size": size},
                                 "price_kes": index * 1000 + (i + 1) * 100,
                                 "prices": {"KES": index * 1000 + (i + 1) * 100}, "in_stock": True})
        rows.append(_product(index, name, index * 1000 + 100, variants=variants))
    return rows


@pytest.fixture
def catalog(monkeypatch):
    rows = _garments()

    async def get(*_):
        return rows

    async def none(*_):
        return None

    monkeypatch.setattr(messaging, "catalog_items", get)
    monkeypatch.setattr(promotions, "campaign_now", none)
    return rows


def _call(args, *, words=(), currency="USD", compact=True, locked=False):
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", currency=currency,
                            channel="messenger", market_locked=locked, read_only=True,
                            compact_catalog=compact, customer_words=words)
    full = asyncio.run(tools._search_catalog(args, ctx))
    view = projection.project_search_result(full, args, enabled=compact, customer_words=words)
    return full, view, ctx


def _length(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


def test_broad_catalogue_candidate_preserves_all_options_and_server_evidence(catalog):
    args = {"query": "cassock"}
    full, candidate, ctx = _call(args, words=("How much is a cassock?",))
    before, _, _ = _call(args, words=("How much is a cassock?",), compact=False)
    assert full == before
    assert len(full["results"]) == len(candidate["results"]) == 8
    assert len(ctx.seen_products) == 8 and all(len(row["variants"]) == 12 for row in ctx.seen_products)
    for original, compact in zip(full["results"], candidate["results"]):
        summary = compact["variant_summary"]
        assert summary["count"] == len(original["variants"])
        assert [summary["label_prefix"] + label for label in summary["choice_labels"]] == [v["label"] for v in original["variants"]]
        assert compact["product_id"] == original["product_id"] and compact["sku"] == original["sku"]
        assert compact["currency"] == original["currency"]
        assert compact["price_range"] == original["price_range"]
        assert compact["price"] == "" and summary["selected"] is False
        assert "variants" not in compact
    assert quote_followup.extract_quote([{"tool": "search_catalog", "out": candidate}],
                                        "Fictional Pattern 1 Cassock is $11.") == []
    assert candidate["range"] == full["range"]
    assert _length(candidate) < _length(full) * .60
    print(f"broad 8 parents/96 variants: {_length(full)} -> {_length(candidate)} bytes")


def test_candidate_only_schema_and_legacy_path(catalog):
    original = copy.deepcopy(tools.TOOLS)
    offered = projection.compact_catalog_tools(tools.TOOLS)
    assert tools.TOOLS == original
    before = original[0]["input_schema"]["properties"]
    after = offered[0]["input_schema"]["properties"]
    assert "detail" not in before and "variant" not in before
    assert after["detail"]["enum"] == ["auto", "full"] and "variant" in after
    assert offered[1:] == original[1:]
    full, view, _ = _call({"query": "cassock"}, compact=False)
    assert view is full


@pytest.mark.parametrize("args,words", [
    ({"query": "cassock", "detail": "full"}, ()),
    ({"query": "cassock"}, ("Compare all colours and sizes",)),
    ({"query": "cassock"}, ("show me all options",)),
    ({"query": "cassock"}, ("Nataka rangi zote",)),
    ({"query": "cassock"}, ("Je voudrais les tailles",)),
    ({"query": "cassock"}, ("I want red",)),
    ({"query": "cassock"}, ("We need 3 cassocks",)),
    ({"query": "cassock"}, ("we need 2 cassocks and 3 shirts",)),
])
def test_detailed_comparisons_and_selected_preferences_keep_full_evidence(catalog, args, words):
    full, candidate, _ = _call(args, words=words)
    # Exact repeated policy phrases may still be shared at response level;
    # every selected-option detail and price remains identical.
    for expected, actual in zip(full["results"], candidate["results"]):
        restored = {key: candidate.get("policy_notes", {}).get(value, value) if isinstance(value, str) else value
                    for key, value in actual.items()}
        assert restored == expected
    assert all(row.get("variants") for row in full["results"])


def test_exact_variant_by_sku_or_label_hydrates_same_current_price(catalog):
    p = catalog[2]
    v = p["variants"][5]
    label = variant_label(p["name"], v)
    for args in ({"query": p["sku"], "variant": v["sku"]},
                 {"query": p["name"], "variant": label}, {"query": v["sku"]}, {"query": label}):
        full, candidate, ctx = _call(args)
        assert full["selected_variant"] == {"product_id": p["hub_product_id"], "variant_id": v["variant_id"],
                                             "sku": v["sku"], "label": label,
                                             "price": v["price_kes"] / 100, "currency": "USD"}
        assert len(full["results"][0]["variants"]) == len(p["variants"])
        assert ctx.seen_products == [p]
        row = candidate["results"][0]
        assert len(row["variants"]) == 1
        assert row["variants"][0]["label"] == label
        assert row["price"] == row["variants"][0]["price"] == v["price_kes"] / 100
        assert row["currency"] == "USD" and "price_range" not in row
        assert row["variants"][0]["sku"] == v["sku"]
    # The current catalogue wins over the previous lookup's figure.
    v["price_kes"] += 1000
    v["prices"]["KES"] = v["price_kes"]
    _, current, _ = _call({"query": v["sku"]})
    assert current["results"][0]["price"] == v["price_kes"] / 100


def test_explicit_parent_sku_returns_only_its_current_full_variants(catalog):
    row = catalog[4]
    full, view, _ = _call({"query": row["sku"]})
    assert len(full["results"]) == 1
    assert full["results"][0]["sku"] == row["sku"]
    assert full == view and len(view["results"][0]["variants"]) == 12


def test_preselected_variant_quantity_and_currency(catalog):
    v = catalog[0]["variants"][1]
    args = {"query": catalog[0]["sku"], "variant": v["sku"], "currency": "KES"}
    full, view, ctx = _call(args, words=("We need 2 cassocks",), locked=True)
    assert ctx.currency == "USD" and "currency_note" in view
    selected = view["results"][0]["variants"][0]
    assert selected["quantity"] == 2 and selected["line_total"] == v["price_kes"] / 100 * 2
    assert full["results"][0]["variants"][1]["line_total"] == selected["line_total"]


def test_invalid_variant_or_different_parent_is_never_guessed(catalog):
    for args in ({"query": catalog[0]["sku"], "variant": "FIX-MISSING"},
                 {"query": catalog[1]["sku"], "variant": catalog[0]["variants"][0]["sku"]}):
        full, view, ctx = _call(args)
        assert not full["results"] and view == full and not ctx.seen_products
    # A duplicate SKU across distinct rows cannot be selected by guessing.
    catalog[0]["variants"][0]["sku"] = catalog[1]["variants"][0]["sku"]
    full, _, _ = _call({"query": catalog[1]["variants"][0]["sku"]})
    assert not full["results"]


def test_duplicate_label_price_preserves_explicit_sku(catalog):
    p = catalog[0]
    first = p["variants"][0]
    duplicate = {**first, "sku": "OTHER-FIX", "variant_id": 999}
    p["variants"].append(duplicate)
    full, view, _ = _call({"query": p["sku"], "variant": duplicate["sku"]})
    assert full["selected_variant"]["variant_id"] == 999
    assert view["results"][0]["variants"][0]["sku"] == "OTHER-FIX"


def test_unpriced_variant_stays_visible_and_selected_unpriced_never_quotes_parent(catalog):
    v = catalog[0]["variants"][0]
    v["price_kes"] = 0
    v["prices"]["KES"] = 0
    full, view, _ = _call({"query": "cassock"})
    assert view["results"][0]["variants"] == full["results"][0]["variants"]
    _, selected, _ = _call({"query": v["sku"]})
    row = selected["results"][0]
    assert row["price"] == "" and "no current Hub price" in row["price_status"]
    assert row["variants"][0]["sku"] == v["sku"]


def test_offer_does_not_defer_and_cannot_show_parent_offer_as_selected(catalog, monkeypatch):
    async def campaign(*_):
        return {"scope": "all", "name": "Fictional", "percent": 10, "ends_on": "2099-12-31"}
    monkeypatch.setattr(promotions, "campaign_now", campaign)
    monkeypatch.setattr(settings, "offer_price_after_grant", False)
    full, view, _ = _call({"query": "cassock"})
    assert all("variants" in row for row in view["results"])
    v = catalog[0]["variants"][-1]
    _, hydrated, _ = _call({"query": v["sku"]})
    row = hydrated["results"][0]
    assert row["variants"][0]["offer_price"] == promotions.offer_price({"percent": 10}, row["price"])
    assert "offer_price" not in row["offer_available"]
    assert "hold" in row["offer_available"]


def test_quantity_family_preserves_quote_guard(catalog):
    full, view, ctx = _call({"query": "cassock"}, words=("We need 12 cassocks",))
    assert view == full and ctx.comparison_pending
    assert all(row["comparison_option"] for row in full["results"])
    assert "Confirm which option" in asyncio.run(tools._update_cart({"action": "add"}, ctx))["error"]
    assert "selected option" in asyncio.run(tools._prepare_quotation({}, ctx))["error"]


def test_partial_matches_and_no_catalogue_are_not_compacted(catalog):
    for row in catalog:
        row["catalog_metadata"] = {}  # no Hub-declared family resolves the broad expression
    full, view, _ = _call({"query": "cassock impossibletestword"})
    assert all(row.get("match") == "partial" for row in full["results"])
    assert all(row.get("variants") for row in view["results"])
    catalog.clear()
    full, view, _ = _call({"query": "cassock"})
    assert full["catalogue_unavailable"] and full == view


def test_piece_pack_bundle_and_companion_facts_survive_projection(catalog):
    catalog[:] = [
        _product(1, "Fictional Cup 50 pcs", 2500, family="cups", selling_unit="pack", units_per_sale=50),
        _product(2, "Fictional Cup", 100, family="cups", selling_unit="piece", units_per_sale=1),
        _product(3, "Fictional Kit", 5000, family="kits", included_items=[{"product_id": 1, "quantity": 2}]),
    ]
    full, view, _ = _call({"query": "cups"}, words=("100 pieces",))
    assert full == view
    by_id = {row["product_id"]: row for row in view["results"]}
    assert by_id[1]["quantity"] == 2 and by_id[1]["line_total"] == 50
    assert by_id[2]["quantity"] == 100 and by_id[2]["line_total"] == 100
    full, view, _ = _call({"query": "Fictional Kit"})
    assert view["results"][0].get("set") == full["results"][0].get("set")


def test_policy_deduplication_retains_exact_text(catalog):
    full, view, _ = _call({"query": "cassock"})
    assert view["policy_notes"]
    for source, candidate in zip(full["results"], view["results"]):
        for field in ("ask_next", "goes_with_note", "caution"):
            if field in candidate:
                assert view["policy_notes"].get(candidate[field], candidate[field]) == source[field]
    assert full == copy.deepcopy(full)
