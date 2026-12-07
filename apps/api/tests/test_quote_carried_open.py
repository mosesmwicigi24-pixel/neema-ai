"""OPEN — the verified quote is not yet carried from the reply to the saved
follow-up and to checkout (improvement instructions, 7 Dec 2026, section 4).

`tests/test_figure_binding.py` closes the reply gate: a wrong price no longer
goes out. What the follow-up RECORDS from a reply is a separate reading
(`services/quote_followup.extract_quote`) and still has the faults the outside
audit reproduced. Each case below is the expected behaviour, marked
`xfail(strict=True)`: it fails today, and the day it is fixed this file fails
until the mark is removed — so the item cannot be closed by accident.

Still to be written when the fix is built: one test that drives a turn end to
end and asserts that the accepted reply, the saved follow-up and the checkout
total name the same item, amount and currency.
"""
import json
import pathlib

import pytest

import app.main  # noqa: F401
from app.services import quote_followup as qf

_HUB = {r["name"]: r for r in json.loads(
    (pathlib.Path(__file__).parent / "fixtures" / "catalog_snapshot_2026_10_05.json").read_text())}
GOLD, SILVER = _HUB["Golden Communion Tray"], _HUB["Silver Communion Tray"]


def _search(*rows, currency="USD", **extra):
    return [{"tool": "search_catalog", "input": {}, "out": {"currency": currency, "results": [
        dict({"name": r["name"], "price": r["prices"][currency], "currency": currency}, **extra)
        for r in rows]}}]


@pytest.mark.xfail(strict=True, reason="open: the follow-up records the silver tray for a reply about the gold one")
def test_a_price_is_recorded_only_for_the_item_it_was_said_of():
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is $180.")
    assert got == []


@pytest.mark.xfail(strict=True, reason="open: the follow-up records USD 220 for a reply that said KES 220")
def test_a_price_is_recorded_only_in_the_currency_it_was_said_in():
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is KES 220.")
    assert got == []


@pytest.mark.xfail(strict=True, reason="open: an offer amount is recorded with no grant behind it")
def test_an_offer_amount_is_recorded_only_when_the_offer_was_granted():
    tools = _search(GOLD, offer_available={"offer_price": 198.0, "percent": 10})
    got = qf.extract_quote(tools, "The Golden Communion Tray is $198 with the offer.")
    assert got == []                  # no apply_offer result with granted=True in this turn


def test_a_right_quote_is_recorded_as_said():
    """What already works, and must keep working through the fix."""
    got = qf.extract_quote(_search(SILVER, GOLD), "The Golden Communion Tray is $220.")
    assert [(q["name"], float(q["price"]), q["currency"]) for q in got] == [("Golden Communion Tray", 220.0, "USD")]
