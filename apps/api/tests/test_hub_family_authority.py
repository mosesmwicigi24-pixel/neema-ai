"""Exercise Hub-driven families without real network, AI, or catalogue writes."""
import asyncio

import app.main  # noqa: F401
from app.agent import review, tools
from app.core.synonyms import one_product_family, range_for, range_members
from app.services import post_catalog, promotions


def product(pid, name, price, key=None, aliases=(), unit="piece", units=1):
    row = {"hub_product_id": pid, "id": pid, "sku": f"F{pid}", "name": name,
           "slug": f"fixture-{pid}", "price": price, "aliases": [], "description": "",
           "category": "Fictional Catalogue", "catalog_metadata": {}}
    if key:
        row["catalog_metadata"] = {
            "family_key": key, "family_name": key.title(), "family_aliases": list(aliases),
            "selling_unit": unit, "units_per_sale": units,
        }
    return row


def test_new_members_renaming_and_retirement_follow_live_metadata_only():
    first = product(1, "Amber Lantern", 900, "lighting", ("lanterns", "amber range"))
    second = product(2, "Blue Lantern", 700, "lighting", ("lanterns",))
    unrelated = product(3, "Lantern Stand", 50)
    rows = [first, second, unrelated]
    assert range_for("lanterns") is None
    assert range_for("lanterns", [unrelated]) is None
    assert tools._kind_members("lanterns", [unrelated]) == []
    assert range_members(range_for("lanterns", rows), rows) == [second, first]
    assert tools._kind_members("amber range", rows) == [first]
    assert tools._kind_members("Amber Lantern", rows) == [first]
    assert range_for("Amber Lantern", rows) is None

    added = product(4, "New Fixture", 100, "lighting", ("lanterns",))
    renamed = {**first, "name": "Amber Lamp"}
    current = [renamed, unrelated, added]
    assert range_members(range_for("lanterns", current), current) == [added, renamed]
    assert tools._kind_members("lanterns", current) == [added, renamed]


def test_conflicting_alias_and_exact_product_do_not_create_a_range():
    first = product(1, "Amber Lantern", 900, "lighting", ("lanterns", "festival"))
    second = product(2, "Silver Bell", 700, "bells", ("bells", "festival"))
    assert range_for("festival", [first, second]) is None
    assert range_for("lanterns and bells", [first, second]) is None
    assert range_for("Amber Lantern", [first, second]) is None
    assert range_members(None, [first, second]) == []


def test_pack_family_and_caption_require_hub_facts():
    a = product(1, "Sample Tokens 200PCS", 100, "tokens", ("sample tokens",), "pack", 200)
    b = product(2, "Sample Tokens 500PCS", 200, "tokens", ("sample tokens",), "pack", 500)
    jar = product(3, "Token Jar", 800)
    rows = [a, b, jar]
    assert one_product_family(a) == "Tokens"
    assert not one_product_family({**a, "catalog_metadata": {}})
    assert post_catalog.declared_family("Sample tokens", rows)["family"] == [a["slug"], b["slug"]]
    assert post_catalog.declared_family("500 pcs sample tokens", rows) is None
    assert post_catalog.declared_family("Token Jar for serving the sample tokens", rows) is None
    assert range_for("we need a bowl for sample tokens", rows) is None
    assert range_for("how much for sample tokens", rows) is not None


def test_hub_family_search_reports_truncation_and_authoritative_quantity(monkeypatch):
    rows = [product(i, f"Finish {i} Lantern", i * 100, "lighting", ("lanterns",))
            for i in range(1, 11)]
    rows.append(product(20, "Lantern Stand", 1))

    async def catalogue(db, redis):
        return rows

    async def no_campaign(redis):
        return None

    monkeypatch.setattr(tools.svc, "catalog_items", catalogue)
    monkeypatch.setattr(promotions, "campaign_now", no_campaign)
    ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", currency="USD",
                            channel="messenger", read_only=True, customer_words=("100 lanterns",))
    result = asyncio.run(tools._search_catalog({"query": "lanterns"}, ctx))
    assert result["range"]["total_matches"] == 10
    assert result["range"]["remaining_count"] == 2
    assert len(result["results"]) == 8
    assert [row["price"] for row in result["results"]] == list(range(1, 9))
    assert all(row.get("line_total") == row["price"] * 100 for row in result["results"])


def test_set_rule_does_not_invent_components():
    base = product(1, "Fictional Serving Tray", 100, "serving", ("serving sets",))
    assert review.item_issues("How much is the set?", base)[0].startswith(review.SET_NEEDS_CONFIRMATION)
    assert not post_catalog.is_set_row(base)
    complete = {**base, "catalog_metadata": {**base["catalog_metadata"], "selling_unit": "set"}}
    assert post_catalog.is_set_row(complete)
    assert review.item_issues("How much is the set?", complete) == []

def test_multilingual_family_words_resolve_using_hub_members(monkeypatch):
    rows = [product(1, "Fixture Communion Cups", 100, "cups", ("communion cups",)),
            product(2, "Fixture Glass Cups", 200, "cups", ("communion cups",)),
            product(3, "Fixture Brass Cups", 300, "cups", ("communion cups",))]
    # Both older records carry the same local alias. A new member of their
    # Hub family must still be included even before its own alias is added.
    rows[0]["aliases"] = rows[1]["aliases"] = ["vikombe vya ushirika"]

    async def catalogue(db, redis):
        return rows

    async def no_campaign(redis):
        return None

    monkeypatch.setattr(tools.svc, "catalog_items", catalogue)
    monkeypatch.setattr(promotions, "campaign_now", no_campaign)
    for query in ("vikombe vya ushirika", "gobelets de communion"):
        ctx = tools.ToolContext(db=None, redis=None, wa_id="fictional", currency="USD",
                                channel="messenger", read_only=True)
        result = asyncio.run(tools._search_catalog({"query": query}, ctx))
        assert result["range"]["total_matches"] == 3
        assert [r["product_id"] for r in result["results"]] == [1, 2, 3]
