"""SAID ONCE (audit, 2026-11-05): a set's contents, a price, our address are
told to a customer once; from then on the next turn is reminded, and the
search row says "the set" instead of listing the pieces again."""
import asyncio

import app.main  # noqa: F401 — registers models
from app.agent import said_once as so

SET = {"slug": "cassock-set", "name": "Cassock Set", "price": 19500, "price_usd": 200,
       "description": "Complete cassock outfit in one order — cassock, stole, belt, "
                      "straight collar shirt and a 12 inch clergy collar."}
MITRE = {"slug": "mitre", "name": "Mitre", "price": 5500, "price_usd": 60, "description": "A bishop's mitre."}
CATALOG = [SET, MITRE, {"slug": "cassock", "name": "Cassock", "price": 13000, "price_usd": 120},
           {"slug": "stole", "name": "Single Sided Stole", "price": 2500, "price_usd": 25},
           {"slug": "belt", "name": "Cincture Belt", "price": 2200, "price_usd": 30},
           {"slug": "shirt", "name": "Straight Collar Shirt", "price": 2500, "price_usd": 30}]


class _Redis:
    def __init__(self):
        self.h, self.ttl = {}, {}

    async def hset(self, k, f, v):
        self.h.setdefault(k, {})[f] = v

    async def hgetall(self, k):
        return dict(self.h.get(k, {}))

    async def expire(self, k, s):
        self.ttl[k] = s


def test_the_set_contents_and_its_price_are_noticed_once_said():
    reply = ("This is our Cassock Set at KES 19,500, everything included: the cassock, a stole, "
             "a belt, a straight collar shirt and a 12 inch clergy collar. Which colour?")
    facts = dict(so.facts_in_reply(reply, [SET], CATALOG, currency="KES"))
    from app.services.post_catalog import set_components
    contents_key = so.set_key(SET, set_components(SET, CATALOG), CATALOG)
    assert contents_key and facts[contents_key].startswith("Cassock Set comes with cassock, stole")
    assert facts["price:cassock-set:KES"] == "Cassock Set at KES 19,500"
    # naming the set without listing it is not "contents told"
    facts = dict(so.facts_in_reply("The Cassock Set is KES 19,500.", [SET], CATALOG, currency="KES"))
    assert not any(k.startswith("set:") for k in facts) and "price:cassock-set:KES" in facts
    # a plain row has no contents; its price is still noted
    facts = dict(so.facts_in_reply("The Mitre is KES 5,500.", [MITRE], CATALOG, currency="KES"))
    assert list(facts) == ["price:mitre:KES"]


def test_our_address_and_payment_lines_are_noticed():
    assert dict(so.facts_in_reply("We're at Sonalux Building, Moi Avenue.", [], CATALOG)) == {"address": "our shop address"}
    assert "payment" in dict(so.facts_in_reply("Pay to M-Pesa 0727 891 989.", [], CATALOG))
    assert so.facts_in_reply("Thank you, God bless.", [], CATALOG) == []


def test_the_next_turn_is_reminded_and_the_row_says_the_set():
    r = _Redis()
    reply = ("Our Cassock Set is KES 19,500: the cassock, a stole, a belt, a straight collar shirt "
             "and a 12 inch clergy collar.")
    asyncio.run(so.remember(r, "whatsapp", "254700000001",
                            so.facts_in_reply(reply, [SET], CATALOG, currency="KES")))
    said = asyncio.run(so.told(r, "whatsapp", "254700000001"))
    from app.services.post_catalog import set_components
    contents_key = so.set_key(SET, set_components(SET, CATALOG), CATALOG)
    assert contents_key and set(said) == {contents_key, "price:cassock-set:KES"}
    n = so.note(said, currency="KES")
    assert "ALREADY TOLD THIS CUSTOMER" in n and "say 'the set'" in n and "Cassock Set at KES 19,500" in n
    assert so.set_keys(said) == frozenset({contents_key})
    assert "Cassock Set at KES 19,500" not in so.note(said, currency="USD")
    assert r.ttl[so._key("whatsapp", "254700000001")] == so.TTL
    assert so.note({}) == "" and asyncio.run(so.told(None, "whatsapp", "x")) == {}


def test_the_search_row_marks_a_set_already_told(monkeypatch):
    from app.agent.tools import ToolContext, _search_catalog

    async def _cat(db, redis):
        return CATALOG
    monkeypatch.setattr("app.services.messaging.catalog_items", _cat)
    from app.services.post_catalog import set_components
    contents_key = so.set_key(SET, set_components(SET, CATALOG), CATALOG)
    assert contents_key
    ctx = ToolContext(db=None, redis=None, wa_id="254700000001", currency="KES",
                      said=frozenset({contents_key}))
    out = asyncio.run(_search_catalog({"query": "cassock set"}, ctx))
    rows = {r["name"]: r for r in out.get("results", [])}
    assert rows["Cassock Set"]["set"]["already_told"] is True
    assert "do not list the pieces again" in rows["Cassock Set"]["set"]["note"]
    fresh = asyncio.run(_search_catalog({"query": "cassock set"},
                                        ToolContext(db=None, redis=None, wa_id="x", currency="KES")))
    assert "already_told" not in {r["name"]: r for r in fresh["results"]}["Cassock Set"]["set"]


def test_run_turn_reads_the_note_and_records_the_reply():
    import inspect
    from app.agent import runtime
    src = inspect.getsource(runtime.run_turn)
    assert src.index("_so.told(redis, channel, key)") < src.index("llm.complete(system=sys_blocks")
    assert "set_keys(_said)" in src
    assert "remember_delivered(" not in src
    accepted = inspect.getsource(runtime._record_accepted_private_reply)
    assert "remember_delivered(" in accepted


def test_partial_or_stale_set_never_suppresses_undelivered_components():
    from app.services.post_catalog import set_components
    reply = "The Cassock Set includes the cassock and a stole."
    assert not any(k.startswith("set:") for k, _ in so.facts_in_reply(reply, [SET], CATALOG))
    key = so.set_key(SET, set_components(SET, CATALOG), CATALOG)
    changed = {**SET, "description": "Complete outfit — cassock, stole, belt and collar."}
    assert key and so.set_key(changed, set_components(changed, CATALOG), CATALOG) != key
    partial_catalogue = {**SET, "description": "Complete outfit — cassock, stole, mysterycomponent."}
    assert set_components(partial_catalogue, CATALOG)  # previous product talk preserved
    assert so.set_key(partial_catalogue, set_components(partial_catalogue, CATALOG), CATALOG) is None


def test_currency_price_memory_requires_named_exact_amount_and_correct_market():
    facts = dict(so.facts_in_reply("Cassock Set is USD 195.", [SET], CATALOG, currency="USD"))
    assert facts["price:cassock-set:USD"] == "Cassock Set at USD 195"
    assert not so.facts_in_reply("Cassock Set is USD 195.", [SET], CATALOG, currency="KES")
    assert not so.facts_in_reply("Cassock Set is USD 200.", [SET], CATALOG, currency="USD")
    assert not so.facts_in_reply("Cassock Set and the Mitre cost USD 195 total.", [SET, MITRE], CATALOG, currency="USD")


def test_memory_records_delivered_content_only_with_evidence():
    r = _Redis()
    r.h["said:whatsapp:fictional"] = {"set:cassock-set": "2027-01-01|untrusted prior memory"}
    assert asyncio.run(so.told(r, "whatsapp", "fictional")) == {}
    ctx = {"seen": [SET], "currency": "KES", "catalog": CATALOG}
    asyncio.run(so.remember_delivered(r, "whatsapp", "fictional", "Cassock Set is KES 19,500.", ctx))
    assert asyncio.run(so.told(r, "whatsapp", "fictional")) == {"price:cassock-set:KES": "Cassock Set at KES 19,500"}


def test_do_not_assign_bundle_component_price_to_parent():
    set_row = {**SET, "bundle_rows": [{"slug": "stole", "name": "Stole", "price": 2500}]}
    assert not so.facts_in_reply("Cassock Set is KES 2,500.", [set_row], CATALOG, currency="KES")


def test_named_components_sold_separately_do_not_mark_set_complete():
    reply = ("The Cassock Set does not include the cassock, a stole, a belt, "
             "a straight collar shirt and a 12 inch clergy collar. They are sold separately.")
    assert not any(k.startswith("set:") for k, _ in so.facts_in_reply(reply, [SET], CATALOG))
