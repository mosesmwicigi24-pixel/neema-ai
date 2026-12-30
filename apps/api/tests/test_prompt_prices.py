"""Commercial prices must be read from Hub, not supplied by instructions."""
import pytest
import app.main  # noqa: F401
from app.agent import prompt_prices
from app.agent.prompt import build_system_prompt
from app.agent.runtime import _public_comment_addendum, _meta_addendum


@pytest.mark.parametrize("currency", ["KES", "USD", "ZMW"])
def test_no_static_product_price_in_instructions(currency):
    text = build_system_prompt(currency=currency)
    assert prompt_prices.unlisted(text) == []
    assert prompt_prices.unlisted(text + ' "Fixture product costs KES 9,000."') == ["KES 9,000"]
    assert prompt_prices.unlisted(_public_comment_addendum(currency)) == []
    assert prompt_prices.unlisted(_meta_addendum(currency)) == []
    assert prompt_prices.status()["examples"] == 0
