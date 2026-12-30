"""The right product, the right photos (owner, 2026-12-14).

A customer on Messenger, writing in French, asked for the communion trays,
was shown the range, pointed at the gold one, agreed one of it, and was then
sent the SILVER tray's photos "in the meantime", two of them shelf pictures
with gold trays in them.

Four things, as one unit, model-free:
  * at most four photos of a product, in the hub's own order;
  * a general question about one kind shows the main photo of every one;
  * a photo that shows another finish, or two finishes side by side, is left
    out of a product whose name states one finish (shadow first);
  * once an item is on the order, the same item in another finish or colour
    goes out only on the customer's own words asking for it.
"""
import asyncio
import json

import pytest

import app.main  # noqa: F401
from app.agent import tools
from app.core import hub_client
from app.services import catalog_photo_guard as g
from family_fixture_data import declare_fixture_families


class _Redis:
    def __init__(self):
        self.kv, self.h, self.sets, self.published = {}, {}, {}, []

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def incr(self, k):
        self.kv[k] = int(self.kv.get(k) or 0) + 1

    async def expire(self, k, s):
        return True

    async def hset(self, name, k, v):
        self.h.setdefault(name, {})[k] = v

    async def hdel(self, name, k):
        self.h.get(name, {}).pop(k, None)

    async def hgetall(self, name):
        return dict(self.h.get(name, {}))

    async def sadd(self, name, v):
        s = self.sets.setdefault(name, set())
        if v in s:
            return 0
        s.add(v)
        return 1

    async def publish(self, ch, msg):
        self.published.append((ch, json.loads(msg)))


def _row(name, slug, *urls, price=100):
    return {"name": name, "slug": slug, "price": price * 100, "price_usd": price,
            "images": [{"url": u, "thumb": u + "?t"} for u in urls],
            "image_url": urls[0] if urls else None,
            "thumbnail_url": (urls[0] + "?t") if urls else None}


# The catalogue of the incident: the silver tray carries four photos, the
# second and fourth are shelf pictures with stacks of gold trays in them.
S1, S2, S3, S4 = ("https://hub/silver-1.webp", "https://hub/shelf-a.webp",
                  "https://hub/silver-3.webp", "https://hub/shelf-b.webp")
GOLD = _row("Golden Communion Tray", "golden-communion-tray", "https://hub/gold-1.webp", price=220)
SILVER = _row("Silver Communion Tray", "silver-communion-tray", S1, S2, S3, S4, price=180)
WOODEN = _row("Wooden tray", "wooden-tray", "https://hub/wood-1.webp", price=50)
KETTLE = _row("Communion Refiller Kettle (Silver)", "refiller-silver-kettle",
              "https://hub/kettle-1.webp", price=55)
CATALOGUE = [GOLD, SILVER, WOODEN, KETTLE]
# The rest of the shop's trays, and its neighbours, for the general question.
ALUMINIUM = _row("Aluminium Tray", "aluminium-tray", "https://hub/alu-1.webp", price=70)
BREAD_GOLD = _row("Golden  bread tray", "gold-bread-tray", "https://hub/bg-1.webp", price=140)
BREAD_SILVER = _row("Silver Bread Tray", "silver-bread-tray", "https://hub/bs-1.webp", price=130)
SMALL_WOOD = _row("Small Wooden Communion Tray (50 cups)", "small-wooden-communion-tray",
                  "https://hub/sw-1.webp", price=30)
STACKED = _row("Double Stacked Silver Tray Set", "double-stacked-silver-tray-set",
               "https://hub/ds-1.webp", price=360)
CONTAINER = _row("Small Bread Tray Container (Size 10)", "small-bread-tray-container",
                 "https://hub/bc-1.webp", price=27)
CUPS = _row("Plastic Communion Cups", "plastic-communion-cups", "https://hub/cups-1.webp", price=5)
CHALICE = _row("Small Chalice Cup", "small-chalice-cup", "https://hub/ch-1.webp", price=90)
SHOP = [GOLD, SILVER, WOODEN, KETTLE, ALUMINIUM, BREAD_GOLD, BREAD_SILVER, SMALL_WOOD, STACKED,
        CONTAINER, CUPS, CHALICE]
declare_fixture_families(SHOP)
# One product, six angles, in the order staff set in the hub: covered, half
# open, with its cups, lid off, and two more.
ANGLES = ["https://hub/g-covered.webp", "https://hub/g-half-open.webp", "https://hub/g-cups.webp",
          "https://hub/g-lid-off.webp", "https://hub/g-5.webp", "https://hub/g-6.webp"]
GOLD_SIX = _row("Golden Communion Tray", "golden-communion-tray", *ANGLES, price=220)


# ── which finish a name states ───────────────────────────────────────────────

@pytest.mark.parametrize("name,finish", [
    ("Golden Communion Tray", "gold"),
    ("Silver Communion Tray", "silver"),
    ("Gold bread tray", "gold"),
    ("Aluminium Tray", "silver"),                         # a white metal reads as silver
    ("Wooden tray", "wood"),
    ("Communion Refiller Kettle (Silver)", "silver"),
    ("Chalice Cup - Medium Sized Gold Coated Stainless Steel", "gold"),   # steel is a material
    ("Refiller Bottle 500ML", None),                      # states no finish
    ("Gold and Silver Chalice Pair", None),               # states two: not judged
    ("Cream Gold Chasuble", None),                        # a vestment: a fabric colour is not a finish
    ("White Cassock", None),
    ("Goldsmith Cross", None),                            # no word inside a word
    ("", None), (None, None),
])
def test_the_finish_a_name_states(name, finish):
    assert g.expected_finish(name) == finish


# ── reading and judging a photo ──────────────────────────────────────────────

def test_a_finish_reading_is_parsed_strictly():
    assert g.parse_finish('{"main": "silver", "also": ["gold", "silver", "other", "plastic"], '
                          '"conf": "high"}') == {"main": "silver", "also": ["gold"], "conf": "high"}
    assert g.parse_finish('here: {"main":"Gold","also":[],"conf":"HIGH"}') == {
        "main": "gold", "also": [], "conf": "high"}
    assert g.parse_finish('{"main": "silver", "conf": "high"}')["also"] == []
    for bad in ("", "silver", '{"main": "shiny", "also": [], "conf": "high"}',
                '{"main": "gold", "also": [], "conf": "certain"}', '{"main": gold}'):
        assert g.parse_finish(bad) is None


@pytest.mark.parametrize("name,reading,why", [
    # the incident: the silver tray's shelf pictures
    ("Silver Communion Tray", {"main": "silver", "also": ["gold"], "conf": "high"}, "mixed"),
    ("Silver Communion Tray", {"main": "gold", "also": [], "conf": "high"}, "wrong_finish"),
    ("Golden Communion Tray", {"main": "silver", "also": ["gold"], "conf": "high"}, "wrong_finish"),
    ("Silver Communion Tray", {"main": "silver", "also": [], "conf": "high"}, None),
    # a silver kettle with a gold handle: the handle is not another item
    ("Communion Refiller Kettle (Silver)", {"main": "silver", "also": [], "conf": "high"}, None),
    # unsure, or unreadable as a finish: the photo stays
    ("Silver Communion Tray", {"main": "gold", "also": [], "conf": "medium"}, None),
    ("Silver Communion Tray", {"main": "silver", "also": ["gold"], "conf": "low"}, None),
    ("Silver Communion Tray", {"main": "other", "also": ["gold"], "conf": "high"}, None),
    ("Silver Communion Tray", None, None),
    # a name that states no finish, or a vestment, is never judged
    ("Refiller Bottle 500ML", {"main": "gold", "also": ["silver"], "conf": "high"}, None),
    ("Cream Gold Chasuble", {"main": "silver", "also": [], "conf": "high"}, None),
])
def test_a_photo_is_flagged_only_on_a_confident_other_finish(name, reading, why):
    assert g.judge_finish(name, reading) == why


def _scripted(readings):
    asked = []

    async def _read(llm, url):
        asked.append(url)
        return readings.get(url)
    return _read, asked


def test_the_audit_records_in_shadow_and_tells_nobody(monkeypatch):
    read, asked = _scripted({
        S1: {"main": "silver", "also": [], "conf": "high"},
        S2: {"main": "silver", "also": ["gold"], "conf": "high"},
        S3: {"main": "silver", "also": [], "conf": "high"},
        S4: {"main": "gold", "also": ["silver"], "conf": "high"},
        "https://hub/gold-1.webp": {"main": "gold", "also": [], "conf": "high"},
        "https://hub/wood-1.webp": {"main": "wood", "also": [], "conf": "high"},
        "https://hub/kettle-1.webp": {"main": "silver", "also": [], "conf": "high"}})
    monkeypatch.setattr(g, "read_finish", read)
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "shadow")
    r = _Redis()
    rep = asyncio.run(g.audit_finish(r, CATALOGUE, llm=object()))
    assert rep["read"] == 7 and len(asked) == 7
    assert {(f["photo"], f["why"]) for f in rep["flagged"]} == {(2, "mixed"), (4, "wrong_finish")}
    assert set(asyncio.run(g.finish_flagged(r))) == {S2, S4}
    assert r.published == []                                   # shadow: staff are not told
    # read once: the second run asks the model nothing
    asyncio.run(g.audit_finish(r, CATALOGUE, llm=object()))
    assert len(asked) == 7
    view = asyncio.run(g.health_view(r))["finish"]
    assert view["mode"] == "shadow" and view["photos_read"] == 7 and len(view["flagged"]) == 2
    assert "also shows gold items beside the silver one" in g.finish_words(rep["flagged"][0])


def test_the_audit_is_bounded_per_run_and_off_reads_nothing(monkeypatch):
    read, asked = _scripted({u: {"main": "silver", "also": [], "conf": "high"}
                             for u in (S1, S2, S3, S4)})
    monkeypatch.setattr(g, "read_finish", read)
    r = _Redis()
    rep = asyncio.run(g.audit_finish(r, [SILVER], llm=object(), per_run=3))
    assert rep["read"] == 3 and rep["skipped"] == 1
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "off")
    asked.clear()
    assert asyncio.run(g.audit_finish(_Redis(), [SILVER], llm=object()))["read"] == 0 and asked == []


def test_live_tells_staff_once_and_a_replaced_photo_is_read_afresh(monkeypatch):
    read, _ = _scripted({S1: {"main": "silver", "also": [], "conf": "high"},
                         S2: {"main": "silver", "also": ["gold"], "conf": "high"},
                         S3: {"main": "silver", "also": [], "conf": "high"},
                         S4: {"main": "silver", "also": [], "conf": "high"},
                         "https://hub/silver-2-new.webp": {"main": "silver", "also": [], "conf": "high"}})
    monkeypatch.setattr(g, "read_finish", read)
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    r = _Redis()
    asyncio.run(g.audit_finish(r, [SILVER], llm=object()))
    asyncio.run(g.audit_finish(r, [SILVER], llm=object()))
    assert len(r.published) == 1
    body = r.published[0][1]["body"]
    assert "Silver Communion Tray" in body and "photo 2" in body and "Neema will not send it" in body
    # staff replace the photo in the hub: a new URL, read afresh, nothing flagged for it
    fixed = _row("Silver Communion Tray", "silver-communion-tray", S1,
                 "https://hub/silver-2-new.webp", S3, S4, price=180)
    assert asyncio.run(g.audit_finish(r, [fixed], llm=object()))["flagged"] == []


# ── what a card sends: the hub's order, the right finish ─────────────────────

def _finish_flags(*urls):
    r = _Redis()
    for u in urls:
        r.h.setdefault(g.FINISH_FLAGGED_KEY, {})[u] = json.dumps(
            {"slug": "silver-communion-tray", "name": "Silver Communion Tray", "photo": 2, "why": "mixed"})
    return r


def test_shadow_sends_as_before_and_live_leaves_the_mixed_photos_out(monkeypatch):
    r = _finish_flags(S2, S4)
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "shadow")
    assert asyncio.run(g.clean_photos(r, SILVER)) == (S1 + "?t", [S1, S2, S3, S4])
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    assert asyncio.run(g.clean_photos(r, SILVER)) == (S1 + "?t", [S1, S3])


def test_a_flagged_primary_gives_way_to_the_next_photo_in_the_hubs_order(monkeypatch):
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    assert asyncio.run(g.clean_photos(_finish_flags(S1), SILVER)) == (S2 + "?t", [S2, S3, S4])


def test_the_finish_check_never_leaves_a_product_without_a_photo(monkeypatch):
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    assert asyncio.run(g.clean_photos(_finish_flags(S1, S2, S3, S4), SILVER)) == (
        S1 + "?t", [S1, S2, S3, S4])


def test_a_product_that_states_no_finish_is_untouched_by_it(monkeypatch):
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    plain = _row("Refiller Bottle 500ML", "refiller-bottle", S1, S2)
    assert asyncio.run(g.clean_photos(_finish_flags(S2), plain)) == (S1 + "?t", [S1, S2])


def test_the_hubs_primary_comes_first_then_its_sort_order():
    # "primary, then 1 and 2": the order staff set in the hub is the order sent.
    images = hub_client._map_images({"images": [
        {"image_url": "c", "sort_order": 2}, {"image_url": "p", "is_primary": True, "sort_order": 9},
        {"image_url": "a", "sort_order": 0}, {"image_url": "b", "sort_order": 1}]})
    assert [i["url"] for i in images] == ["p", "a", "b", "c"]


# ── the item they chose stays theirs ─────────────────────────────────────────

@pytest.mark.parametrize("name,chosen,alt", [
    ("Silver Communion Tray", ["Golden Communion Tray"], "Golden Communion Tray"),
    ("Communion Refiller Kettle (Gold)", ["Communion Refiller Kettle (Silver)"],
     "Communion Refiller Kettle (Silver)"),
    ("Black Cassock", ["White Cassock"], "White Cassock"),
    ("Aluminium Tray", ["Wooden tray"], "Wooden tray"),
    ("Golden Communion Tray", ["Golden Communion Tray"], None),          # it IS the chosen item
    ("Silver Communion Tray", ["Golden Communion Tray", "Silver Communion Tray"], None),
    ("Silver Bread Tray", ["Golden Communion Tray"], None),              # another item
    ("Small Wooden Communion Tray (50 cups)", ["Golden Communion Tray"], None),
    ("Double Stacked Silver Tray Set", ["Golden Communion Tray"], None),
    ("Communion Refiller Kettle (Silver)", ["Golden Communion Tray"], None),
    ("Silver Communion Tray", [], None),
    ("Gold", ["Silver"], None),                                          # nothing left to compare
])
def test_what_counts_as_the_same_item_in_another_finish(name, chosen, alt):
    assert tools.alternative_of(name, chosen) == alt


def _wire(monkeypatch, *, order=(), redis=None, catalogue=None):
    """The card tool with the incident's catalogue, the customer's order as
    given, and the delivery captured."""
    async def _cat(db, r):
        return catalogue if catalogue is not None else CATALOGUE

    async def _cart(db, wa_id, channel="whatsapp"):
        return {"items": [{"name": n, "qty": 1} for n in order]}
    monkeypatch.setattr(tools.svc, "catalog_items", _cat)
    monkeypatch.setattr(tools.cartmod, "get_cart", _cart)
    sent = []

    async def _deliver(cards, extras, ctx):
        sent.append(([c["name"] for c in cards], [cards[0]["image"]] + list(extras)))
        return {"ok": True, "sent_cards": len(cards), "album_photos": len(extras)}
    monkeypatch.setattr(tools, "_deliver_cards", _deliver)

    def ctx(*words):
        return tools.ToolContext(db=None, redis=redis, wa_id="psid_test", currency="USD",
                                 channel="messenger", customer_words=tuple(words))
    return sent, ctx


def test_a_general_enquiry_shows_every_tray_one_card_each(monkeypatch):
    # "Le plateau de la Sainte Cène" / "présentez-nous ses différents plateaux"
    sent, ctx = _wire(monkeypatch)
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Golden Communion Tray", "Silver Communion Tray", "Wooden tray"]},
        ctx("Ok présentez nous ses différents plateau")))
    assert out["sent_cards"] == 3 and "not_sent" not in out
    assert sent == [(["Golden Communion Tray", "Silver Communion Tray", "Wooden tray"],
                     ["https://hub/gold-1.webp?t"])]            # one photo each, no galleries


def test_one_product_with_six_angles_sends_the_first_four_in_the_hubs_order(monkeypatch):
    # covered, half open, with its cups, lid off: the four staff put first.
    sent, ctx = _wire(monkeypatch, catalogue=[GOLD_SIX, SILVER])
    out = asyncio.run(tools._send_product_cards({"products": ["Golden Communion Tray"]}, ctx()))
    assert out["sent_cards"] == 1 and out["album_photos"] == 3
    assert sent == [(["Golden Communion Tray"], [ANGLES[0] + "?t", ANGLES[1], ANGLES[2], ANGLES[3]])]


# ── a general question: the main photo of every one ──────────────────────────

def _names(sent):
    return sent[0][0]


def test_do_you_have_trays_shows_the_main_photo_of_every_tray_cheapest_first(monkeypatch):
    sent, ctx = _wire(monkeypatch, catalogue=SHOP)
    out = asyncio.run(tools._send_product_cards({"all_of": "trays"}, ctx("Do you have trays?")))
    assert out["sent_cards"] == 9 and out["album_photos"] == 0 and "more_of_this_kind" not in out
    assert _names(sent) == [
        "Small Bread Tray Container (Size 10)", "Small Wooden Communion Tray (50 cups)",
        "Wooden tray", "Aluminium Tray", "Silver Bread Tray", "Golden  bread tray",
        "Silver Communion Tray", "Golden Communion Tray", "Double Stacked Silver Tray Set"]
    assert sent[0][1] == ["https://hub/bc-1.webp?t"]          # one photo each: no galleries


def test_a_range_the_owner_declared_is_shown_as_he_drew_it(monkeypatch):
    # "communion trays" is the trays and sets, never the bread trays.
    sent, ctx = _wire(monkeypatch, catalogue=SHOP)
    asyncio.run(tools._send_product_cards({"all_of": "communion trays"}, ctx()))
    assert _names(sent) == ["Small Wooden Communion Tray (50 cups)", "Wooden tray", "Aluminium Tray",
                            "Silver Communion Tray", "Golden Communion Tray",
                            "Double Stacked Silver Tray Set"]
    sent.clear()
    asyncio.run(tools._send_product_cards({"all_of": "golden trays"}, ctx()))
    assert _names(sent) == ["Golden Communion Tray"]


def test_a_kind_is_the_name_and_not_what_comes_with_it(monkeypatch):
    # "cups" is the cups: not the chalice cup's neighbours, not a tray "(50 cups)".
    sent, ctx = _wire(monkeypatch, catalogue=SHOP)
    asyncio.run(tools._send_product_cards({"all_of": "kettle"}, ctx()))
    assert _names(sent) == ["Communion Refiller Kettle (Silver)"]
    names = [p["name"] for p in tools._kind_members("cups", SHOP)]
    assert "Small Wooden Communion Tray (50 cups)" not in names and "Plastic Communion Cups" in names
    assert [p["name"] for p in tools._kind_members("chalices", SHOP)] == ["Small Chalice Cup"]
    assert tools._kind_members("sofa", SHOP) == [] and tools._kind_members("", SHOP) == []


def test_a_kind_with_more_than_the_limit_shows_the_cheapest_and_says_so(monkeypatch):
    sent, ctx = _wire(monkeypatch, catalogue=SHOP)
    monkeypatch.setattr(tools.settings, "product_range_max", 4, raising=False)
    out = asyncio.run(tools._send_product_cards({"all_of": "tray"}, ctx()))
    assert out["sent_cards"] == 4 and out["more_of_this_kind"] == 5
    assert "Ask what they are looking for" in out["more_note"]
    assert _names(sent)[-1] == "Aluminium Tray"


def test_a_kind_we_do_not_have_is_an_error_and_nothing_is_sent(monkeypatch):
    sent, ctx = _wire(monkeypatch, catalogue=SHOP)
    out = asyncio.run(tools._send_product_cards({"all_of": "sofa"}, ctx()))
    assert sent == [] and "no product of the kind" in out["error"]
    assert "error" in asyncio.run(tools._send_product_cards({}, ctx()))


def test_every_tray_after_a_choice_still_holds_the_other_finish_of_the_chosen_one(monkeypatch):
    # He chose gold, then asks what other trays there are: the range is shown,
    # and the silver twin of his tray goes only on his words.
    sent, ctx = _wire(monkeypatch, catalogue=SHOP, order=["Golden Communion Tray"])
    out = asyncio.run(tools._send_product_cards({"all_of": "tray"}, ctx("Ok")))
    assert out["not_sent"] == ["Silver Communion Tray"] and out["sent_cards"] == 8
    sent.clear()
    out = asyncio.run(tools._send_product_cards(
        {"all_of": "tray", "customer_asked": "quels autres plateaux avez-vous"},
        ctx("Quels autres plateaux avez-vous ?")))
    assert out["sent_cards"] == 9 and "not_sent" not in out


def test_the_incident_gold_is_on_the_order_and_silver_is_not_sent_in_the_meantime(monkeypatch):
    r = _Redis()
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"], redis=r)
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Silver Communion Tray"]}, ctx("Mais moi je suis en Côte d'Ivoire")))
    assert sent == []                                           # nothing left the building
    assert out["ok"] is False and out["sent_cards"] == 0
    assert out["not_sent"] == ["Silver Communion Tray"]
    assert "Golden Communion Tray" in out["not_sent_why"] and "another finish" in out["not_sent_why"]
    assert "customer_asked" in out["next_step"] and "in the meantime" in out["next_step"]
    assert [v for k, v in r.kv.items() if k.startswith("cards:alt_held:")] == [1]


def test_the_item_they_chose_is_always_sent(monkeypatch):
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"])
    out = asyncio.run(tools._send_product_cards({"products": ["Golden Communion Tray"]}, ctx()))
    assert out["sent_cards"] == 1 and "not_sent" not in out
    assert sent == [(["Golden Communion Tray"], ["https://hub/gold-1.webp?t"])]


def test_any_customer_sentence_is_not_an_ask_unless_it_is_theirs(monkeypatch):
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"])
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Silver Communion Tray"], "customer_asked": "show me the silver one"},
        ctx("Mais moi je suis en Côte d'Ivoire")))             # words they never wrote
    assert sent == [] and out["not_sent"] == ["Silver Communion Tray"]
    assert "not in what they wrote" in out["not_sent_why"]


def test_they_ask_to_see_silver_too_and_it_is_shown_without_the_shelf_pictures(monkeypatch):
    monkeypatch.setattr(g.settings, "catalog_photo_finish", "live")
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"], redis=_finish_flags(S2, S4))
    words = "Montrez-moi aussi le plateau en argent"
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Silver Communion Tray"], "customer_asked": "montrez-moi aussi le plateau en argent"},
        ctx(words)))
    assert out["sent_cards"] == 1 and "not_sent" not in out
    assert sent == [(["Silver Communion Tray"], [S1 + "?t", S3])]   # silver only, hub order


def test_a_comparison_after_the_choice_sends_theirs_and_holds_the_other(monkeypatch):
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"])
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Golden Communion Tray", "Silver Communion Tray"]}, ctx("Ok")))
    assert sent == [(["Golden Communion Tray"], ["https://hub/gold-1.webp?t"])]
    assert out["ok"] is True and out["not_sent"] == ["Silver Communion Tray"]
    # and with their words, both go: the comparison stays open
    sent.clear()
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Golden Communion Tray", "Silver Communion Tray"],
         "customer_asked": "quelle est la différence avec l'argent"},
        ctx("Quelle est la différence avec l'argent ?")))
    assert sent[0][0] == ["Golden Communion Tray", "Silver Communion Tray"] and "not_sent" not in out


def test_another_item_altogether_is_never_held(monkeypatch):
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"])
    out = asyncio.run(tools._send_product_cards(
        {"products": ["Communion Refiller Kettle (Silver)", "Wooden tray"]}, ctx()))
    assert out["sent_cards"] == 2 and "not_sent" not in out


def test_shadow_counts_and_sends_as_before_and_off_does_nothing(monkeypatch):
    r = _Redis()
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"], redis=r)
    monkeypatch.setattr(tools.settings, "chosen_item_guard", "shadow")
    out = asyncio.run(tools._send_product_cards({"products": ["Silver Communion Tray"]}, ctx()))
    assert out["sent_cards"] == 1 and "not_sent" not in out and len(sent) == 1
    assert [v for k, v in r.kv.items() if k.startswith("cards:alt_held:")] == [1]
    monkeypatch.setattr(tools.settings, "chosen_item_guard", "off")
    out = asyncio.run(tools._send_product_cards({"products": ["Silver Communion Tray"]}, ctx()))
    assert out["sent_cards"] == 1 and len(sent) == 2
    assert [v for k, v in r.kv.items() if k.startswith("cards:alt_held:")] == [1]


def test_an_unreadable_order_never_blocks_a_photo(monkeypatch):
    sent, ctx = _wire(monkeypatch, order=["Golden Communion Tray"])

    async def _broken(db, wa_id, channel="whatsapp"):
        raise RuntimeError("database away")
    monkeypatch.setattr(tools.cartmod, "get_cart", _broken)
    out = asyncio.run(tools._send_product_cards({"products": ["Silver Communion Tray"]}, ctx()))
    assert out["sent_cards"] == 1 and len(sent) == 1


def test_the_summary_of_what_was_sent_leaves_out_what_was_held():
    from app.agent import review
    text = review.actions_text([{
        "tool": "send_product_cards",
        "input": {"products": ["Golden Communion Tray", "Silver Communion Tray"]},
        "out": {"ok": True, "sent_cards": 1, "album_photos": 0,
                "not_sent": ["Silver Communion Tray"]}}])
    assert "Golden Communion Tray" in text and "Silver Communion Tray" not in text


def test_the_tool_tells_the_model_about_four_photos_the_kind_and_the_customers_words():
    spec = next(t for t in tools.TOOLS if t["name"] == "send_product_cards")
    assert "up to four" in spec["description"] and "customer_asked" in spec["description"]
    assert {"products", "all_of", "customer_asked"} <= set(spec["input_schema"]["properties"])
    assert spec["input_schema"]["required"] == []        # `products` or `all_of`


def test_her_instructions_carry_the_one_exception_to_never_dump_the_menu():
    from app.agent.prompt import build_system_prompt
    p = " ".join(build_system_prompt(country_iso="KE", currency="KES").split())
    assert "NEVER dump the menu" in p                     # the rule stands
    assert "a GENERAL question about one kind of thing" in p and "`all_of`" in p
