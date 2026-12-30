"""Lessons from the first real end-to-end order (WA-260808-M6NMK, 2026-08-08).

Moses ordered 200pcs of communion bread and paid KES 500 by M-Pesa. The order
worked — and surfaced four defects:
 1. Neema quoted a 250pcs pack that doesn't exist, corrected herself twice,
    and re-offered what was already accepted. The hub had three wafer packs
    (200/500/1000pcs) whose sizes are IN the product names all along.
 2. When he typed "Paid", she announced "payment received" while the hub still
    showed the proof UNDER REVIEW — a confirmation she had no right to give.
 3. The payment/receipt page showed no customer name or phone (hub-side fix).
 4. The real paid confirmation (the hub event) carried no receipt link.
"""
import asyncio
import json
import types

import app.main  # noqa: F401 — registers all SQLAlchemy models
from app.core.config import settings
from app.agent.prompt import build_system_prompt


def _flat() -> str:
    return " ".join(build_system_prompt(country_iso="KE", currency="KES").split())


# ── 1: pack sizes come from product names, options offered once ──────────────

def test_pack_sizes_are_read_from_names_not_guessed():
    flat = _flat()
    assert "THE NAME CARRIES THE PACK" in flat
    assert "never guessed, never averaged" in flat
    assert "present the fitting options TOGETHER" in flat
    assert "never drip corrections" in flat
    assert "never re-offer its siblings or re-confirm what the customer has already accepted" in flat


# ── 2: "paid" is a claim until the hub confirms ──────────────────────────────

def test_paid_is_verified_before_it_is_confirmed():
    flat = _flat()
    assert '"PAID" IS A CLAIM UNTIL THE HUB CONFIRMS IT' in flat
    assert "call `check_order_status` in that SAME turn" in flat
    assert 'NEVER announce "payment received/confirmed" on their word alone' in flat


# ── 4: the paid thank-you carries a short receipt link ───────────────────────

class _Redis:
    def __init__(self): self.kv = {}
    async def set(self, k, v, nx=None, ex=None):
        self.kv[k] = v
        return True


class _DB:
    def __init__(self, row): self._row = row
    async def execute(self, *a, **k):
        row = self._row
        return types.SimpleNamespace(scalar_one_or_none=lambda: row)


def test_receipt_link_is_shortened_through_our_redirect(monkeypatch):
    from app.services import hub_events as he
    monkeypatch.setattr(settings, "media_public_url", "https://neema.bethanyhouse.co.ke")
    row = types.SimpleNamespace(hub_payment_url="https://hub.bethanyhouse.co.ke/pay/longtoken123")
    r = _Redis()
    out = asyncio.run(he._receipt_link_for(_DB(row), r, {"order_number": "WA-260808-M6NMK"}))
    assert out.startswith("https://neema.bethanyhouse.co.ke/api/o/")
    ref = out.rsplit("/", 1)[1]
    stored = json.loads(r.kv[f"waref:{ref}"])
    assert stored["target"].endswith("/pay/longtoken123")


def test_receipt_link_degrades_gracefully(monkeypatch):
    from app.services import hub_events as he
    # No stored order → no link, never an error.
    assert asyncio.run(he._receipt_link_for(_DB(None), _Redis(),
                                            {"order_number": "WA-X"})) == ""
    # No public base → the raw target still goes out.
    monkeypatch.setattr(settings, "media_public_url", "")
    row = types.SimpleNamespace(hub_payment_url="https://hub.bethanyhouse.co.ke/pay/t")
    out = asyncio.run(he._receipt_link_for(_DB(row), None, {"order_number": "WA-X"}))
    assert out.endswith("/pay/t")


def test_celebration_and_template_paths_carry_the_receipt():
    import inspect
    from app.services import hub_events as he
    src = inspect.getsource(he._celebrate)
    assert "_receipt_link_for" in src
    assert "Include their receipt link" in src
    assert 'status_word += f". Receipt: {receipt}"' in src


# ── the General Nodier thread: chosen means chosen; trays stack ──────────────
# He said "silver tray"; asked for "the stackable tray … with a reserve of 200
# cups" — and was offered the GOLD tray as an alternative (he had to repeat
# "we want the silver one"), with 200 cups priced separately although every
# tray carries its 40 plastic cups free, and 200 cups of reserve means five
# trays stacked.

def test_chosen_means_chosen():
    flat = _flat()
    assert "CHOSEN MEANS CHOSEN" in flat
    assert "never re-offer its siblings" in flat
    assert ('A feature question ("does it stack?") is answered within their '
            "chosen line") in flat


def test_tray_trade_facts_cups_free_and_stacking():
    flat = _flat()
    assert "COMMUNION TRAYS" in flat
    assert "when Hub confirms inclusion" in flat
    # the fact now rides the list's LEAD-IN line (brevity contract, 2026-08-12)
    assert "it belongs in the LEAD-IN line that introduces them" in flat
    assert "Charge only for EXTRA cups" in flat
    assert "calculate using that record's verified capacity" in flat
    # confirmed in ONE line that does NOT restate the cups fact (say-once)
    assert "State included pieces, capacity and stackability only where the specific Hub record supports them" in flat
    assert "never re-attach it to later quotes, cart lines or totals" in flat
    assert "Never price the included cups separately" in flat


def test_price_flinch_offers_the_humbler_line_at_the_same_count():
    """Owner's note (2026-08-08): if the tray total feels like much, propose
    the aluminium at the SAME stacked count (cups still free) without dropping
    the silver — elegance, durability, easy maintenance stay on the table."""
    flat = _flat()
    assert "the price makes them flinch" in flat
    assert "SAME count and configuration where compatible" in flat
    assert "Offer a cheaper compatible option only after checking its Hub facts" in flat
    assert "attributes visible in the image or verified in Hub" in flat
    assert "Reduce the LINE before the COUNT" in flat
    assert "never choose down for them" in flat
    # And CHOSEN MEANS CHOSEN sanctions exactly this one exception.
    assert "or the price makes them flinch" in flat


# ── the Asraya miss: name what is SHOWN, and link what you NAMED ─────────────
# She commented "Cost please" on a VIDEO of stacked aluminium trays. The reply
# called it the "Silver Communion Tray" ($180 — it was the $70 aluminium; all
# trays photograph shiny) and the order link pointed at a THIRD product, the
# silver-bread-tray, because the CTA blindly took seen_products[0].

def test_metal_finish_is_not_the_product_line():
    flat = _flat()
    assert "METAL FINISH IS NOT THE PRODUCT LINE" in flat
    assert "use Hub identity, not appearance alone" in flat
    assert "using the Hub's descriptions, photos and variants" in flat
    assert "quote BOTH prices in one line" in flat


def test_comment_addendum_identifies_by_the_ladder():
    from app.agent.runtime import _public_comment_addendum
    a = " ".join(_public_comment_addendum("USD").split())
    assert "IDENTIFY THE PRODUCT in this order" in a
    assert "features over finish" in a
    assert "a shiny stackable tray with lids is the ALUMINIUM line" in a
    assert "OUR RECORDS of this post" in a
    assert "Give both closest options rather than guessing" in a


def test_order_link_points_at_the_product_the_reply_named():
    from app.agent.runtime import _product_matching_answer
    seen = [{"name": "Silver Bread Tray", "slug": "silver-bread-tray"},
            {"name": "Silver Communion Tray", "slug": "silver-communion-tray"}]
    answer = "The Silver Communion Tray is $180 — comes with lid, stand and basin."
    assert _product_matching_answer(answer, seen)["slug"] == "silver-communion-tray"
    # No answer text (over-cap path) → first seen, unchanged behaviour.
    assert _product_matching_answer("", seen)["slug"] == "silver-bread-tray"
    # Answer names nothing we saw → first seen.
    assert _product_matching_answer("Karibu!", seen)["slug"] == "silver-bread-tray"
    assert _product_matching_answer("x", []) == {}


def test_comment_flow_uses_the_matching_product():
    import inspect
    import app.agent.runtime as runtime
    src = inspect.getsource(runtime)
    assert "_product_matching_answer(answer, seen_products)" in src


# ── history wisdom: a post identified once stays identified ──────────────────

class _PPRedis:
    def __init__(self): self.kv = {}
    async def set(self, k, v, nx=None, ex=None):
        self.kv[k] = v
        return True
    async def get(self, k): return self.kv.get(k)


def test_post_product_memory_round_trip():
    from app.agent import runtime
    r = _PPRedis()
    asyncio.run(runtime._remember_post_product(
        r, "facebook", "post123",
        {"name": "Aluminium Communion Tray", "slug": "aluminium-tray",
         "hub_product_id": 7}))
    got = asyncio.run(runtime._recall_post_product(r, "facebook", "post123"))
    assert got["name"] == "Aluminium Communion Tray"
    assert got["slug"] == "aluminium-tray"
    # Unknown post / no redis → empty, never an error.
    assert asyncio.run(runtime._recall_post_product(r, "facebook", "other")) == {}
    assert asyncio.run(runtime._recall_post_product(None, "facebook", "post123")) == {}
    # A nameless product is never recorded.
    asyncio.run(runtime._remember_post_product(r, "facebook", "p2", {"slug": "x"}))
    assert asyncio.run(runtime._recall_post_product(r, "facebook", "p2")) == {}


def test_post_records_feed_resolution_and_compose():
    import inspect
    from app.agent import runtime
    # The over-cap resolver consults the post's identity (records, else the
    # deterministic ladder) before guessing from the caption…
    src = inspect.getsource(runtime._resolve_post_product)
    assert "_post_identity" in src
    # …the identity helper recalls, deep-resolves, and remembers…
    src_id = inspect.getsource(runtime._post_identity)
    assert "_recall_post_product" in src_id and "resolve_post" in src_id
    # …the compose context tells the model to price the recorded product…
    src2 = inspect.getsource(runtime.run_turn)
    assert "Our records identify this post's product as" in src2
    # …and the comment flow writes the identification back.
    src3 = inspect.getsource(runtime)
    assert "_remember_post_product(redis, channel, post_id, matched, thumb=thumb)" in src3
