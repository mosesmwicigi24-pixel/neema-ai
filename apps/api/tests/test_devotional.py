"""Owner, 2026-12-07: "check intent more closely and if it is not explicit,
stop chat wisely and accurately. Someone sending scriptures or messages,
appreciate and then go quiet, until a direct enquiry." """
import asyncio
import inspect

import pytest

import app.main  # noqa: F401
from app.agent import cooling
from app.services import devotional as dv


class FakeRedis:
    def __init__(self):
        self.d = {}

    async def incr(self, k):
        self.d[k] = int(self.d.get(k, 0)) + 1
        return self.d[k]

    async def expire(self, k, s):
        return True

    async def delete(self, k):
        self.d.pop(k, None)


@pytest.mark.parametrize("text", [
    "John 3:16 For God so loved the world that he gave his only Son",
    "Good morning. Psalm 23 The Lord is my shepherd, I shall not want.",
    "1 Cor. 13:4-7 Love is patient, love is kind",
    "I am the bread of life. John 6:35",                       # bread is a verse here, not an order
    "May the Lord bless you and keep you, amen",
    "Praise God! Jesus is Lord over this ministry, hallelujah",
    "Zaburi 23:1 Bwana ndiye mchungaji wangu",
    "Mungu awabariki sana watumishi wa Bwana, amina",
])
def test_scripture_prayers_and_blessings_are_read_as_devotional(text):
    assert dv.is_devotional(text), text


@pytest.mark.parametrize("text", [
    "John 3:16 God bless you. How much is the cassock?",        # a question
    "Praise the Lord, I need a clergy shirt size 16",          # an item
    "God bless you, send me the price of the chalice amen",    # a price
    "Amen pastor, I will pay on Friday, God bless",            # a way to pay
    "Pastor John 3 pieces of the black one",                   # an order that looks like a verse
    "Mark 2 shirts for me, God bless",
    "Do you have the Bible in Luke 2 print?",
    "Amen",                                                    # a closer: the closer gate's business
    "God bless",
    "Good morning, how are you today",                         # a greeting is not scripture
    "Thank you so much for the fast delivery",
])
def test_an_enquiry_a_closer_or_a_greeting_is_not(text):
    assert not dv.is_devotional(text), text


def test_this_is_the_gap_pacing_left_open():
    """Any digit, and words like bread, wine, cross and pastor, read as a
    buyer to pacing — so a verse was never counted as chat."""
    assert cooling.buying_signal("John 3:16 For God so loved the world")
    assert dv.is_devotional("John 3:16 For God so loved the world")


def _decide(redis, text, monkeypatch=None, **kw):
    return asyncio.run(dv.decide(None, redis, channel="whatsapp", key="K", text=text, **kw))


@pytest.fixture
def quiet(monkeypatch):
    async def nothing_in_play(db, channel, key):
        return False
    monkeypatch.setattr(cooling, "business_in_play", nothing_in_play)


def test_thanked_once_then_quiet_until_a_direct_enquiry(quiet):
    r = FakeRedis()
    first = _decide(r, "Psalm 91:1 He who dwells in the shelter of the Most High")
    assert first["action"] == "note" and "ONE short, warm line" in first["note"]
    assert "no question" in first["note"] and "no offer" in first["note"]
    assert _decide(r, "Isaiah 40:31 they that wait upon the Lord")["action"] == "silence"
    assert _decide(r, "May God bless your day, amen and amen")["action"] == "silence"
    # words that are not an enquiry do not restart the thanks
    assert _decide(r, "ok my brother") is None
    assert _decide(r, "Romans 8:28 all things work together for good")["action"] == "silence"
    # a direct enquiry is answered as always, and the count starts again
    assert _decide(r, "How much is the clergy shirt?") is None
    assert r.d == {}
    assert _decide(r, "Thank you. Psalm 23 The Lord is my shepherd")["action"] == "note"


def test_what_is_left_alone(quiet, monkeypatch):
    r = FakeRedis()
    verse = "John 14:6 I am the way, the truth and the life"
    assert _decide(r, verse, has_media=True) is None                 # a photo: the writer sees it
    assert _decide(None, verse) is None                              # nothing to count with: answered
    assert _decide(r, "Psalm 23. Your order arrived damaged and I want a refund, God help us") is None
    assert r.d == {}

    async def in_play(db, channel, key):
        return True
    monkeypatch.setattr(cooling, "business_in_play", in_play)
    assert _decide(r, verse) is None                                 # an order or cart on the thread
    assert r.d == {}


def test_it_reads_the_message_never_the_sender():
    src = inspect.getsource(dv)
    code = src.split('"""', 2)[2]                                    # past the module's own words
    for word in ("country", "iso", "nationality", "phone", "+9", "pakistan"):
        assert word not in code.lower(), word


def test_the_turn_asks_and_a_silence_is_a_decision_not_a_miss():
    from app.agent import runtime
    src = inspect.getsource(runtime.run_turn)
    part = src.split("from app.services import devotional as _dv")[1][:900]
    assert "_mark_silenced(redis, channel, key)" in part
    assert 'return ""' in part
