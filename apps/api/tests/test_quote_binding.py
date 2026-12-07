"""An accepted reply can only supply a follow-up for its actual quote."""
import json
import pathlib

import app.main  # noqa: F401
from app.services import quote_followup as qf

_HUB = {r["name"]: r for r in json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "catalog_snapshot_2026_10_05.json").read_text())}
GOLD, SILVER = _HUB["Golden Communion Tray"], _HUB["Silver Communion Tray"]


def _search(*rows, currency="USD", **extra):
    return [{"tool": "search_catalog", "input": {}, "out": {"currency": currency, "results": [
        dict({"name": r["name"], "price": r["prices"][currency], "currency": currency}, **extra)
        for r in rows]}}]


def test_a_price_is_recorded_only_for_the_item_it_was_said_of():
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is $180.")
    assert got == []


def test_a_price_is_recorded_only_in_the_currency_it_was_said_in():
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is KES 220.")
    assert got == []


def test_an_offer_amount_is_recorded_only_when_the_offer_was_granted():
    tools = _search(GOLD, offer_available={"offer_price": 198.0, "percent": 10})
    got = qf.extract_quote(tools, "The Golden Communion Tray is $198 with the offer.")
    assert got == []                  # no apply_offer result with granted=True in this turn


def test_a_right_quote_is_recorded_as_said():
    """What already works, and must keep working through the fix."""
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is $220.")
    assert [(q["name"], float(q["price"]), q["currency"]) for q in got] == [("Golden Communion Tray", 220.0, "USD")]


def test_same_price_does_not_name_a_second_item():
    tools = _search(GOLD, SILVER)
    tools[0]["out"]["results"][1]["price"] = 220
    assert [row["name"] for row in qf.extract_quote(tools, "The Golden Communion Tray is USD 220.")] == [GOLD["name"]]


def test_a_grant_only_supports_its_named_item_and_currency():
    tools = _search(GOLD, product_id=50, offer_available={"offer_price": 198})
    tools += [{"tool": "apply_offer", "out": {"product_id": 50, "currency": "USD",
                                             "granted": True, "offer_price": 198}}]
    result = qf.extract_quote(tools, "The Golden Communion Tray is USD 198.")
    assert [(q["product_id"], q["price"], q["currency"], q["quantity"]) for q in result] == [(50, 198, "USD", 1)]
    assert qf.extract_quote(tools, "The Golden Communion Tray is KES 198.") == []
    tools[-1]["out"]["product_id"] = 51
    assert qf.extract_quote(tools, "The Golden Communion Tray is USD 198.") == []


def test_price_must_be_attached_to_the_quantity_and_item_in_the_reply():
    tools = _search(GOLD, product_id=50)
    got = qf.extract_quote(tools, "Two of the Golden Communion Tray come to USD 440.")
    assert [(q["price"], q["quantity"]) for q in got] == [(220, 2)]
    assert qf.extract_quote(tools, "Two of the Golden Communion Tray are USD 440 each.") == []
    assert qf.extract_quote(tools, "The Golden Communion Tray is above your USD 220 budget.") == []


def test_hub_discount_is_compared_to_the_effective_quote_price():
    from app.services.checkout import check_order_lines

    expected = [{"product_id": 50, "variant_id": 502, "quantity": 2, "unit_price": 198}]
    saved = {"hub_order_items": [
        {"product_id": 50, "variant_id": 502, "quantity": 2, "unit_price": 220, "discount_amount": 44}
    ]}
    assert check_order_lines(expected, saved, quote_prices=True) is None
    assert check_order_lines(expected, {}, quote_prices=True) == "unreadable"
    saved["hub_order_items"][0]["discount_amount"] = 40
    assert check_order_lines(expected, saved, quote_prices=True) == "line_prices"
