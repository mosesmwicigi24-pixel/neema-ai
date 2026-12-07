"""The catalogue photo guard (owner, 2026-12-07: "Don't mix up the chasubles
with cassocks"). The hub's "White Cassock" carried one photo, a white
chasuble; "Shofar Horn" carried a photo of stoles. Model-free: the judge, the
audit with a scripted model, and what a product card sends."""
import asyncio
import json
import types

import pytest

import app.main  # noqa: F401
from app.services import catalog_photo_guard as g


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


def _row(name, slug, *urls):
    return {"name": name, "slug": slug,
            "images": [{"url": u, "thumb": u + "?t"} for u in urls],
            "image_url": urls[0] if urls else None,
            "thumbnail_url": (urls[0] + "?t") if urls else None}


# ── the judge ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,shows,conf,bad", [
    ("White Cassock", "chasuble", "high", True),          # the owner's case
    ("Shofar Horn", "stole", "high", True),               # the second one found
    ("White Cassock", "chasuble", "medium", False),       # only a confident reading flags
    ("Cassock", "cassock", "high", False),
    ("Cassock Set", "stole", "high", False),              # a cassock shown with its stole
    ("Canon Gown", "cassock", "high", False),             # same family
    ("Ladies Princess Clergy Dress", "cassock", "high", False),
    ("Chasuble", "alb", "high", False),                   # a chasuble over an alb
    ("Chasuble", "cassock", "high", False),
    ("Cope & Cassock Set", "cope", "high", False),
    ("Cope - Complete Set", "cope", "high", False),
    ("Usher Belt", "stole", "high", False),               # a sash, not a cincture
    ("Cincture Belt", "stole", "high", False),
    ("Straight Collar Shirt", "shirt", "high", False),
    ("Purple Red Self Print Cope", "chasuble", "high", False),
    ("Surplice", "cassock", "high", False),
    ("Cassock", "horn", "high", True),
    ("Golden Communion Tray", "stole", "high", False),    # a name we can't judge
    ("Cassock", "other", "high", False),
])
def test_judge(name, shows, conf, bad):
    assert g.judge(name, shows, conf) is bad


def test_expected_families():
    assert g.expected_families("White Cassock") == {"robe"}
    assert g.expected_families("Cope & Cassock Set") == {"overlay", "robe"}
    assert g.expected_families("Usher Belt") == {"stole"}
    assert g.expected_families("Shofar Horn") == {"horn"}
    assert g.expected_families("Holy Bible") == set()


def test_parse_reading():
    assert g.parse_reading('Sure: {"shows": "chasuble", "conf": "high"}') == {"shows": "chasuble", "conf": "high"}
    assert g.parse_reading('{"shows": "spaceship", "conf": "high"}') is None
    assert g.parse_reading("no json") is None


# ── the audit ────────────────────────────────────────────────────────────────

def _llm(answers):
    calls = []

    class L:
        async def complete(self, system, messages, tools):
            calls.append(messages)
            return types.SimpleNamespace(text=answers.pop(0))
    return L(), calls


def test_the_audit_flags_tells_once_and_never_reads_a_photo_twice(monkeypatch):
    monkeypatch.setattr("app.agent.media.load_image_block",
                        lambda url: {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "x"}})
    r = _Redis()
    catalog = [_row("White Cassock", "white-cassock", "https://hub/12/chasuble.webp"),
               _row("Cassock", "cassock", "https://hub/29/a.jpg"),
               _row("Holy Bible", "bible", "https://hub/7/b.jpg")]       # not judged, not read
    llm, calls = _llm(['{"shows": "chasuble", "conf": "high"}', '{"shows": "cassock", "conf": "high"}'])
    rep = asyncio.run(g.audit(r, catalog, llm=llm))
    assert rep["read"] == 2 and len(calls) == 2
    assert [f["slug"] for f in rep["flagged"]] == ["white-cassock"]
    assert "https://hub/12/chasuble.webp" in r.h[g.FLAGGED_KEY]
    (ch, note), = r.published
    assert "White Cassock" in note["body"] and "chasuble" in note["body"] and "Hub" in note["body"]
    # a second run: no model call, no second alert
    llm2, calls2 = _llm([])
    asyncio.run(g.audit(r, catalog, llm=llm2))
    assert calls2 == [] and len(r.published) == 1


def test_a_replaced_photo_is_a_new_url_and_is_read_again(monkeypatch):
    monkeypatch.setattr("app.agent.media.load_image_block", lambda url: {"type": "image"})
    r = _Redis()
    llm, _ = _llm(['{"shows": "chasuble", "conf": "high"}'])
    asyncio.run(g.audit(r, [_row("White Cassock", "white-cassock", "https://hub/12/old.webp")], llm=llm))
    llm2, calls2 = _llm(['{"shows": "cassock", "conf": "high"}'])
    asyncio.run(g.audit(r, [_row("White Cassock", "white-cassock", "https://hub/12/new.webp")], llm=llm2))
    assert len(calls2) == 1
    assert "https://hub/12/new.webp" not in r.h[g.FLAGGED_KEY]


def test_the_audit_reads_at_most_per_run(monkeypatch):
    monkeypatch.setattr("app.agent.media.load_image_block", lambda url: {"type": "image"})
    r = _Redis()
    cat = [_row(f"Cassock {i}", f"c{i}", f"https://hub/{i}.jpg") for i in range(5)]
    llm, calls = _llm(['{"shows": "cassock", "conf": "high"}'] * 5)
    rep = asyncio.run(g.audit(r, cat, llm=llm, per_run=2))
    assert len(calls) == 2 and rep["skipped"] == 3


# ── what a product card sends ────────────────────────────────────────────────

def _flagged_redis(*urls):
    r = _Redis()
    for u in urls:
        r.h.setdefault(g.FLAGGED_KEY, {})[u] = json.dumps({"slug": "x", "name": "X", "photo": 1,
                                                            "shows": "chasuble"})
    return r


def test_a_flagged_primary_is_replaced_by_the_next_good_photo():
    p = _row("White Cassock", "white-cassock", "https://hub/bad.webp", "https://hub/good.webp")
    card, gallery = asyncio.run(g.clean_photos(_flagged_redis("https://hub/bad.webp"), p))
    assert card == "https://hub/good.webp?t" and gallery == ["https://hub/good.webp"]


def test_a_product_whose_only_photo_is_flagged_goes_without_one():
    p = _row("White Cassock", "white-cassock", "https://hub/bad.webp")
    card, gallery = asyncio.run(g.clean_photos(_flagged_redis("https://hub/bad.webp"), p))
    assert card is None and gallery == []


def test_nothing_flagged_nothing_changes_and_shadow_only_tells(monkeypatch):
    p = _row("White Cassock", "white-cassock", "https://hub/bad.webp", "https://hub/good.webp")
    assert asyncio.run(g.clean_photos(_Redis(), p)) == ("https://hub/bad.webp?t",
                                                         ["https://hub/bad.webp", "https://hub/good.webp"])
    monkeypatch.setattr(g.settings, "catalog_photo_guard", "shadow")
    card, _ = asyncio.run(g.clean_photos(_flagged_redis("https://hub/bad.webp"), p))
    assert card == "https://hub/bad.webp?t"


def test_the_product_card_tool_uses_the_guard(monkeypatch):
    from app.agent import tools
    p = _row("White Cassock", "white-cassock", "https://hub/bad.webp", "https://hub/good.webp")
    p.update(price=130, price_usd=130)

    async def _cat(db, redis):
        return [p]
    monkeypatch.setattr(tools.svc, "catalog_items", _cat)
    sent = []

    async def _deliver(cards, extras, ctx):
        sent.append((cards, extras))
        return {"ok": True}
    monkeypatch.setattr(tools, "_deliver_cards", _deliver)
    ctx = tools.ToolContext(db=None, redis=_flagged_redis("https://hub/bad.webp"), wa_id="web_1",
                            currency="USD", channel="web")
    asyncio.run(tools._send_product_cards({"products": ["White Cassock"]}, ctx))
    (cards, extras), = sent
    assert cards[0]["image"] == "https://hub/good.webp?t"
    assert cards[0]["gallery"] == ["https://hub/good.webp"] and extras == []
