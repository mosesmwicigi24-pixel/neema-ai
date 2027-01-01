"""CHEAPEST FIRST, THEN CLIMB — and say it like a person (owner, 2026-09-16).

"How much is that Holy communion set?" was answered with three dear sets and
a chalice ($280, $600, $650) and "Which one did you have in mind?" — nothing
under $280 when the range starts at a $50 wooden tray, and a chalice is not a
communion set. The owner: "start with the aluminium tray or wooden tray …
silver communion tray at $180 … golden communion tray at $220 … after that
the Aluminium 4-Stack set … you don't quote the Chalice Cup here."

And the photo reply: "The photo shows our Silver Communion Tray, $180 — comes
with lid, holder, basin and 40 cups included free … Tell me a little more and
I'll sort you out" must become "This is our Silver Communion Tray, and it goes
for $180. It comes with a lid, a holder and a basin, and 40 cups are included
in the package for free. Kindly place your order now and let us know how many
trays you may need and how soon you want them delivered." — and nothing after
the order link.

Repo fake style (no DB fixture). Requires Python 3.11 (SQLAlchemy models).
"""
import asyncio
import inspect

import app.main  # noqa: F401 — registers all SQLAlchemy models
from app.agent import runtime as rt
from app.agent import tools
from app.agent.prompt import build_system_prompt
from app.agent.tools import ToolContext, _search_catalog
from app.core.synonyms import range_for, range_members
from family_fixture_data import declare_fixture_families


def _row(pid, name, kes, usd, **extra):
    d = {"hub_product_id": pid, "name": name, "sku": f"S{pid}", "slug": name.lower().replace(" ", "-"),
         "price": kes, "price_usd": usd, "category": "Communion Items",
         "product_type": "simple", "is_producible": False, "description": ""}
    d.update(extra)
    return declare_fixture_families([d])[0]


# The live hub's communion shelf, deliberately out of price order.
CATALOG = [
    _row(1, "Golden Chalice Cup with Paten Set", 65000, 650),
    _row(2, "Double Stacked Silver Tray Set", 36000, 600),
    _row(3, "Aluminium 4-Stack Communion Set — 160 Cups", 28000, 280),
    _row(4, "Silver Communion Tray", 18000, 180,
         description="Silver-tone communion tray for 40 cups, complete with lid, holder and basin."),
    _row(5, "Silver Communion Cups", 100, 10),
    _row(6, "Golden Communion Tray", 22000, 220),
    _row(7, "Communion Wafer Bread 500PCS", 1000, 10),
    _row(8, "Wooden tray", 5000, 50),
    _row(9, "Aluminium Tray", 7000, 70),
    _row(10, "Silver Bread Tray", 13000, 130),
    _row(11, "EFRAT COMMUNION WINE", 3500, 40),
    _row(12, "Brass Chalice Cup", 40000, 400),
]


def _ctx(monkeypatch, currency="USD"):
    async def fake_catalog(db, redis):
        return CATALOG
    monkeypatch.setattr(tools.svc, "catalog_items", fake_catalog)

    async def no_campaign(redis):
        return None
    from app.services import promotions
    monkeypatch.setattr(promotions, "campaign_now", no_campaign)
    return ToolContext(db=None, redis=None, wa_id="PSID1", currency=currency, channel="messenger")


# ── 1. the range table knows a KIND from ONE item ────────────────────────────

def test_a_kind_of_thing_is_a_range_and_one_item_is_not():
    assert range_for("how much is that holy communion set", CATALOG)["name"] == "Trays"
    assert range_for("communion trays", CATALOG)["name"] == "Trays"
    assert range_for("trays for communion", CATALOG)["name"] == "Trays"
    assert range_for("bei ya meza ya bwana", CATALOG)["name"] == "Trays"
    # one member → the ordinary search answers
    assert range_for("silver communion tray", CATALOG) is None
    assert range_for("golden communion tray", CATALOG) is None
    assert range_for("aluminium 4-stack communion set", CATALOG) is None
    # a neighbour is not the range
    assert range_for("chalice", CATALOG) is None
    # wafers are the bread's own range (owner, 2026-10-21), never the trays'
    assert range_for("communion wafers", CATALOG)["name"] == "Communion Bread"


def test_the_range_is_the_trays_and_sets_cheapest_first_and_no_chalice():
    rng = range_for("holy communion set", CATALOG)
    names = [p["name"] for p in range_members(rng, CATALOG)]
    assert names == [
        "Wooden tray",
        "Aluminium Tray",
        "Silver Communion Tray",
        "Golden Communion Tray",
        "Aluminium 4-Stack Communion Set — 160 Cups",
        "Double Stacked Silver Tray Set",
    ]
    for wrong in ("Golden Chalice Cup with Paten Set", "Brass Chalice Cup", "Silver Communion Cups",
                  "Communion Wafer Bread 500PCS", "EFRAT COMMUNION WINE", "Silver Bread Tray"):
        assert wrong not in names, wrong


# ── 2. search_catalog answers the range in that order, and says so ───────────

def test_search_catalog_lists_the_range_cheapest_first_with_the_note(monkeypatch):
    out = asyncio.run(_search_catalog({"query": "how much is that Holy communion set"},
                                      _ctx(monkeypatch)))
    prices = [r["price"] for r in out["results"]]
    # the tray set's hub $600 on KES 36,000 is a stale figure: KES/100 (owner, 2026-10-02)
    assert prices == sorted(prices) and prices[0] == 50 and prices[-1] == 360
    assert [r["name"] for r in out["results"]][:2] == ["Wooden tray", "Aluminium Tray"]
    assert out["range"]["range"] == "Trays"
    assert "CHEAPEST FIRST" in out["range"]["order"]
    assert "Hub-declared" in out["range"]["stay_in_range"]
    names = " ".join(r["name"] for r in out["results"])
    assert "Chalice" not in names and "Wafer" not in names and "Cups" not in names.replace("160 Cups", "")


def test_one_named_item_leads_its_own_search(monkeypatch):
    # The category word "Communion" lets the Silver Bread Tray and the Double
    # Stacked Silver Tray Set match "silver communion tray" too — the row whose
    # NAME carries the words must still come first, whatever it costs.
    out = asyncio.run(_search_catalog({"query": "silver communion tray"}, _ctx(monkeypatch)))
    assert out["results"][0]["name"] == "Silver Communion Tray"
    assert "range" not in out


def test_finish_ranges_lead_with_the_single_tray_and_keep_hub_prices(monkeypatch):
    for finish, currency, prices in (
        ("silver", "USD", [180, 360]), ("silver", "KES", [18000, 36000]),
        ("golden", "USD", [220, 310]), ("golden", "KES", [22000, 31000]),
    ):
        ctx = _ctx(monkeypatch, currency)
        async def catalog(db, redis):
            return [*CATALOG, _row(13, "Golden Communion Tray Set", 31000, 310),
                    _row(14, "Gold Bread Tray", 14000, 140)]

        monkeypatch.setattr(tools.svc, "catalog_items", catalog)
        out = asyncio.run(_search_catalog({"query": f"{finish} communion trays"}, ctx))
        assert out["results"][0]["name"] == f"{finish.title()} Communion Tray"
        assert [r["price"] for r in out["results"]] == prices


def test_ordinary_matches_come_cheapest_first_too(monkeypatch):
    out = asyncio.run(_search_catalog({"query": "chalice"}, _ctx(monkeypatch)))
    prices = [r["price"] for r in out["results"]]
    assert prices == sorted(prices) and prices[0] == 400


# ── 3. the DM is the answer and the link — nothing after ─────────────────────

def test_the_dm_ends_on_the_order_link():
    link = "https://bethanyhouse.co.ke/product/silver-communion-tray?ref=F4F6A7"
    answer = ("This is our Silver Communion Tray, and it goes for $180. It comes with a lid, "
              "a holder and a basin, and 40 cups are included in the package for free. Kindly "
              "place your order now and let us know how many trays you may need and how soon "
              "you want them delivered.")
    dm = rt._dm_text(answer, link, "seed")
    assert dm == f"{answer}\n\nOrder here 👉 {link}"
    assert not hasattr(rt, "_DM_CONTINUE_POOL") and not hasattr(rt, "_SW_DM_CONTINUE_POOL")


# ── 4. the rules carry the owner's words ─────────────────────────────────────

def test_the_rules_say_cheapest_first_and_the_human_shape():
    for currency in ("USD", "KES"):
        p = build_system_prompt(country_iso="KE" if currency == "KES" else "", currency=currency)
        assert "CHEAPEST FIRST, THEN CLIMB (owner rule, 2026-09-16)" in p
        assert "never open with\n  the three dearest" in p
        assert "STAY IN THE RANGE" in p
        # the owner's example, at the length the owner now asks for (audit, 2026-11-05)
        assert "each row's price and the customer's requested quantity" in " ".join(p.split())
        assert "PHOTO" in p
    add = rt._public_comment_addendum("USD")
    assert "SAY IT LIKE A PERSON WHO KNOWS THE STOCK" in add
    assert "exact Hub name, price" in add
    assert "confirmed product details" in add


# ── 5. the ad they tapped is carried into the conversation ───────────────────

def test_the_engine_carries_the_ad_headline_into_the_context():
    src = inspect.getsource(rt.run_turn)
    assert "ad_headline = (await _ad_headline(db, channel, key)) if is_meta else \"\"" in src
    assert "elif ad_headline and _source_allowed" in src
    assert 'ad_headline = str(_current_ref.get("headline") or "")[:200]' in src
    assert "active_product.kinds(ad_headline)" in src
    assert "this customer reached us from our ad" in src


def test_the_ad_headline_comes_from_the_person_state():
    class _Ident:
        person_id = 7

    class _Person:
        state = {"lead_source": "facebook_ad", "ad_ref": {"headline": "Silver Communion Tray — 40 cups"}}

    class _Res:
        def __init__(self, v):
            self._v = v

        def scalar_one_or_none(self):
            return self._v

    class _DB:
        async def execute(self, stmt):
            return _Res(_Ident())

        async def get(self, model, pk):
            return _Person()

    assert asyncio.run(rt._ad_headline(_DB(), "messenger", "PSID")) == "Silver Communion Tray — 40 cups"

    class _NoIdent(_DB):
        async def execute(self, stmt):
            return _Res(None)

    assert asyncio.run(rt._ad_headline(_NoIdent(), "messenger", "PSID")) == ""


# ── silver trays: the $180 tray before the $360 set (owner, 2026-11-20) ──────

def test_silver_trays_lead_with_the_silver_communion_tray():
    for q in ("silver trays", "how much is the silver tray", "silver tray set", "Silver tray sets?"):
        rng = range_for(q, CATALOG)
        assert rng and rng["name"] == "Trays", q
        assert [p["name"] for p in range_members(rng, CATALOG)] == [
            "Silver Communion Tray", "Double Stacked Silver Tray Set"], q
    # one named row is still that row
    assert range_for("double stacked silver tray set", CATALOG) is None
    assert range_for("silver bread tray", CATALOG) is None
    assert range_for("silver communion tray", CATALOG) is None


def test_the_search_answers_silver_trays_cheapest_first(monkeypatch):
    out = asyncio.run(_search_catalog({"query": "silver trays"}, _ctx(monkeypatch)))
    names = [r["name"] for r in out["results"]]
    assert names[:2] == ["Silver Communion Tray", "Double Stacked Silver Tray Set"]
    assert "Silver Bread Tray" not in names
