"""Unit tests for the Meta webhook — signature verification (security-critical)
and inbound identity capture — without booting the app or a DB. Requires Python
3.11.
"""
import asyncio
import hashlib
import hmac
import types

# Full ORM registry so Message() (built inside _capture_events) configures.
import app.models.agent, app.models.conversation, app.models.intercept  # noqa: F401
import app.models.person, app.models.user  # noqa: F401
from app.models.message import Message
from app.routers import meta_webhook as mw
from app.core.config import settings


# ── X-Hub-Signature-256 verification ─────────────────────────────────────────

def _sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def test_signature_valid_and_invalid(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_secret", "s3cr3t", raising=False)
    body = b'{"object":"page","entry":[]}'
    assert mw._valid_signature(body, _sign("s3cr3t", body)) is True
    assert mw._valid_signature(body, _sign("wrong", body)) is False
    assert mw._valid_signature(body, None) is False
    assert mw._valid_signature(body, "garbage") is False
    # tampered body → signature no longer matches
    assert mw._valid_signature(body + b"x", _sign("s3cr3t", body)) is False


def test_signature_skipped_when_no_secret(monkeypatch):
    monkeypatch.setattr(settings, "meta_app_secret", "", raising=False)
    assert mw._valid_signature(b"anything", None) is True   # dev mode: skip


def test_reply_edit_retry_does_not_block_comment_capture(monkeypatch):
    calls = []
    raw_body = b'{"object":"page","entry":[]}'

    class Request:
        headers = {"x-hub-signature-256": _sign("secret", raw_body)}
        app = types.SimpleNamespace(state=types.SimpleNamespace(redis=None))

        async def body(self):
            return raw_body

        async def json(self):
            return {"object": "page", "entry": []}

    async def noop(*args, **kwargs):
        pass

    async def capture_comments(*args, **kwargs):
        calls.append("comments captured")

    async def failed_edit(*args, **kwargs):
        calls.append("edit attempted")
        raise RuntimeError("temporary provider failure")

    monkeypatch.setattr(settings, "meta_app_secret", "secret")
    monkeypatch.setattr(mw, "_capture_events", noop)
    monkeypatch.setattr(mw, "_handle_messenger_calls", noop)
    monkeypatch.setattr(mw, "_capture_comment_events", capture_comments)
    monkeypatch.setattr("app.services.facebook_reply_edits.capture", failed_edit)
    response = asyncio.run(mw.receive_webhook(Request(), types.SimpleNamespace(rollback=noop)))
    assert response.status_code == 502
    assert calls == ["comments captured", "edit attempted"]


# ── Inbound identity capture ─────────────────────────────────────────────────

class _FakeDB:
    def __init__(self, existing_mid=None):
        self._existing_mid = existing_mid   # a mid already stored → dedup path
        self.commits = 0
        self.added = []

    async def execute(self, stmt):          # the dedup SELECT
        return types.SimpleNamespace(scalar_one_or_none=lambda: self._existing_mid)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        self.commits += 1


class _FakeConv:
    def __init__(self, cid="c1"):
        from app.models.conversation import InterceptMode
        self.id = cid
        self.last_message_at = None
        self.last_message_preview = None
        self.intercept_mode = InterceptMode.ai


def _patch(monkeypatch, calls):
    async def fake_person(db, channel, external_id, **kw):
        calls.setdefault("persons", []).append((channel, external_id, kw.get("source")))
        return types.SimpleNamespace(person_id="p-" + external_id)

    async def fake_conv(db, channel, external_id, **kw):
        calls.setdefault("convs", []).append((channel, external_id))
        return _FakeConv()

    monkeypatch.setattr("app.services.identity.resolve_or_create_person", fake_person)
    monkeypatch.setattr("app.services.channel.get_or_create_conversation", fake_conv)


def test_capture_creates_person_conversation_and_message(monkeypatch):
    calls = {}
    _patch(monkeypatch, calls)
    payload = {
        "object": "page",
        "entry": [{"messaging": [
            {"sender": {"id": "PSID_1"}, "message": {"mid": "m1", "text": "hi"}},
            {"sender": {"id": "PSID_2"}, "message": {"mid": "m2", "text": "how much?"}},
            {"sender": {"id": "PAGE"}, "message": {"is_echo": True, "text": "reply"}},   # skipped
            {"delivery": {"mids": ["x"]}},                                              # no sender → skipped
        ]}],
    }
    db = _FakeDB()
    asyncio.run(mw._capture_events(db, "messenger", payload))

    assert [p[1] for p in calls["persons"]] == ["PSID_1", "PSID_2"]   # echo + sender-less skipped
    assert calls["convs"] == [("messenger", "PSID_1"), ("messenger", "PSID_2")]
    msgs = [o for o in db.added if isinstance(o, Message)]
    assert len(msgs) == 2 and all(m.channel == "messenger" and m.wa_id is None for m in msgs)
    assert db.commits == 1


def test_event_media_extracts_attachments():
    # image via payload.url
    assert mw._event_media({"attachments": [
        {"type": "image", "payload": {"url": "https://scontent.xx/p.jpg"}}]}) == (
        "image", "https://scontent.xx/p.jpg")
    # fallback pointing at a real CDN asset → treated as an image
    assert mw._event_media({"attachments": [
        {"type": "fallback", "payload": None, "url": "https://lookaside.fbsbx.com/x.jpg"}]}) == (
        "image", "https://lookaside.fbsbx.com/x.jpg")
    # fallback pointing at a share redirect → treated as a file/link
    assert mw._event_media({"attachments": [
        {"type": "fallback", "url": "https://l.facebook.com/l.php?u=http://ex.com"}]}) == (
        "file", "https://l.facebook.com/l.php?u=http://ex.com")
    # no attachments
    assert mw._event_media({"text": "hi"}) == (None, None)


def test_capture_stores_media_url_and_type(monkeypatch):
    calls = {}
    _patch(monkeypatch, calls)
    payload = {"object": "page", "entry": [{"messaging": [
        {"sender": {"id": "PSID_1"}, "message": {"mid": "img1", "attachments": [
            {"type": "image", "payload": {"url": "https://scontent.xx/p.jpg"}}]}},
    ]}]}
    db = _FakeDB()
    asyncio.run(mw._capture_events(db, "messenger", payload))
    msg = next(o for o in db.added if isinstance(o, Message))
    assert msg.media_type == "image" and msg.media_url == "https://scontent.xx/p.jpg"
    assert msg.text == "[image]"        # placeholder cleaned from "[fallback]"/none


def test_capture_dedupes_on_message_id(monkeypatch):
    calls = {}
    _patch(monkeypatch, calls)
    payload = {"object": "page", "entry": [{"messaging": [
        {"sender": {"id": "PSID_1"}, "message": {"mid": "already-seen", "text": "hi"}},
    ]}]}
    db = _FakeDB(existing_mid="already-seen")   # the dedup SELECT finds it
    asyncio.run(mw._capture_events(db, "messenger", payload))
    assert calls.get("persons", []) == []       # skipped before resolving
    assert db.commits == 0


def test_capture_no_senders_does_not_commit(monkeypatch):
    _patch(monkeypatch, {})
    db = _FakeDB()
    asyncio.run(mw._capture_events(db, "instagram", {"object": "instagram", "entry": []}))
    assert db.commits == 0


# ── Neema-answers-Messenger (agent auto-reply) ───────────────────────────────

def test_messenger_runs_the_same_order_flow_as_whatsapp():
    """Messenger/Instagram close the whole sale in-thread: build the cart, place
    the order in the hub, send payment details. The phone (capture_contact) is
    what makes it a real order; whatsapp_checkout_link stays only as a fallback."""
    from app.agent.runtime import MESSENGER_TOOLS
    names = {t["name"] for t in MESSENGER_TOOLS}
    assert {"update_cart", "get_cart", "create_order", "capture_contact"} <= names
    assert "whatsapp_checkout_link" in names          # fallback, not the plan


def test_plan_comment_actions_by_intent():
    from app.agent.runtime import plan_comment_actions
    assert plan_comment_actions("high") == {"public": True, "style": "answer",
                                            "dm": True, "human": False}
    low = plan_comment_actions("low")
    assert low["public"] is True and low["dm"] is False and low["human"] is False
    neg = plan_comment_actions("negative")
    assert neg["human"] is True and neg["dm"] is False and neg["style"] == "empathy"
    assert plan_comment_actions("spam") == {"public": False, "style": None,
                                            "dm": False, "human": False}


def test_thanks_pool_is_varied_but_stable_per_person():
    """A viral post's praise replies must not read identically — the line is
    picked by the commenter id (stable for one person, varied across people)."""
    import app.agent.runtime as rt
    a = rt._pick(rt._THANKS_POOL, "PSID_A")
    b = rt._pick(rt._THANKS_POOL, "PSID_B")
    assert a in rt._THANKS_POOL and b in rt._THANKS_POOL
    assert rt._pick(rt._THANKS_POOL, "PSID_A") == a          # stable for the same person
    seen = {rt._pick(rt._THANKS_POOL, f"u{i}") for i in range(40)}
    assert len(seen) > 1                                     # genuinely varied across people


def test_order_link_is_short_and_hides_the_wame_target(monkeypatch):
    """The comment must show a short on-brand link, not a 300-char wa.me?text=…
    monster — the real target is stashed in redis for the redirect."""
    import json as _json
    import app.agent.runtime as rt

    class _FakeRedis:
        def __init__(self): self.store = {}
        async def set(self, k, v, ex=None): self.store[k] = v

    monkeypatch.setattr(settings, "whatsapp_handoff_number", "+254712000000", raising=False)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.bethanyhouse.co.ke", raising=False)
    r = _FakeRedis()
    link = asyncio.run(rt._order_link(r, "facebook", "PSID_1", "a black cassock"))
    assert link.startswith("https://neema.bethanyhouse.co.ke/api/o/")   # short, clean
    assert "wa.me" not in link and "%20" not in link                    # no scary encoded URL
    ref = link.rsplit("/", 1)[-1]
    target = _json.loads(r.store[f"waref:{ref}"])["target"]
    assert target.startswith("https://wa.me/254712000000?text=") and ref in target

    # no public host → falls back to the raw wa.me link (still works)
    monkeypatch.setattr(settings, "media_public_url", "", raising=False)
    assert asyncio.run(rt._order_link(r, "facebook", "PSID_1")).startswith("https://wa.me/254712000000?text=")
    # no number → no link
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "", raising=False)
    assert asyncio.run(rt._order_link(r, "facebook", "PSID_1")) == ""


def test_short_link_redirects_to_stored_target():
    import json as _json
    from types import SimpleNamespace
    from app.routers.short_link import order_redirect

    class _R:
        async def get(self, k):
            return _json.dumps({"target": "https://wa.me/254712000000?text=hi"}) if k == "waref:ABC123" else None

    req = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=_R())))
    resp = asyncio.run(order_redirect("ABC123", req))
    assert resp.status_code == 302
    assert resp.headers["location"] == "https://wa.me/254712000000?text=hi"


def test_post_cap_falls_back_after_n_full_replies(monkeypatch):
    """The first N buying comments per post get the full agent reply; beyond the
    cap, over_cap flips True so they get the lighter warm line instead."""
    import app.agent.runtime as rt

    class _FakeRedis:
        def __init__(self): self.v = {}
        async def incr(self, k): self.v[k] = self.v.get(k, 0) + 1; return self.v[k]
        async def expire(self, k, ex): pass

    monkeypatch.setattr(settings, "meta_comment_agent_cap", 3, raising=False)
    r = _FakeRedis()
    results = [asyncio.run(rt._post_over_cap(r, "POST1")) for _ in range(5)]
    assert results == [False, False, False, True, True]     # 3 full, then capped
    assert asyncio.run(rt._post_over_cap(r, "POST2")) is False  # a different post is independent
    # Per-DAY window (live, 2026-08-10: a boosted post burned a 14-day budget in
    # hours and sold nothing for a fortnight) — the key carries today, so the
    # hot post reopens every morning.
    assert all(":2" in k and "POST1" in k for k in r.v if "POST1" in k)
    from datetime import datetime, timezone
    today = f"{datetime.now(timezone.utc):%Y%m%d}"
    assert any(k.endswith(today) for k in r.v)


def test_whatsapp_checkout_link_is_a_tiny_short_link(monkeypatch):
    """A 500-char wa.me?text=… monster in a Messenger chat scares customers —
    the tool returns our short /api/o/{ref} URL; the real wa.me target (with the
    pre-filled order message) lives in redis behind the redirect."""
    import json as _json
    from types import SimpleNamespace
    from app.agent import tools
    from app.agent.tools import _whatsapp_checkout_link
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "+254700111222", raising=False)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)

    # No cart built → the link falls back to resolving the named product (here,
    # nothing matches, so it's a bare opener). Isolate from the DB/catalogue.
    async def empty_cart(db, wa_id, channel="whatsapp"): return {"items": []}
    async def no_match(product, ctx): return []
    monkeypatch.setattr(tools.cartmod, "get_cart", empty_cart)
    monkeypatch.setattr(tools, "_resolve_cart_items", no_match)

    class _R:
        def __init__(self): self.saved = {}
        async def set(self, k, v, ex=None): self.saved[k] = v

    r = _R()
    ctx = SimpleNamespace(db=None, redis=r, wa_id="PSID1", channel="messenger")
    long_order = ("Men's cassock full set: white cassock with black trim/collar/sleeves "
                  "(Kwa Shingo), grey round collar clerical shirt, double-sided stole "
                  "(green & purple), 2 cincture belts (black & grey) - Total $249.")
    out = asyncio.run(_whatsapp_checkout_link({"product": long_order}, ctx))
    assert out["link"] == f"https://neema.example/api/o/{out['ref']}"   # tiny
    stored = _json.loads(r.saved[f"waref:{out['ref']}"])
    assert stored["target"].startswith("https://wa.me/254700111222?text=")
    assert "cassock" in stored["target"].lower()          # opener keeps the gist…
    assert "Total" not in stored["target"]                # …but never the full breakdown
    assert stored["channel"] == "messenger" and stored["external_id"] == "PSID1"

    # no public host → raw wa.me link still works
    monkeypatch.setattr(settings, "media_public_url", "", raising=False)
    out2 = asyncio.run(_whatsapp_checkout_link({"product": "black cassock"}, ctx))
    assert out2["link"].startswith("https://wa.me/254700111222?text=")

    # redis down → raw link too, so the pre-filled message isn't lost behind
    # a redirect that would forget it
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)
    ctx2 = SimpleNamespace(db=None, redis=None, wa_id="PSID1", channel="messenger")
    out3 = asyncio.run(_whatsapp_checkout_link({}, ctx2))
    assert out3["link"].startswith("https://wa.me/254700111222?text=")

    # no number configured → a clean error, not a broken link
    monkeypatch.setattr(settings, "whatsapp_handoff_number", "", raising=False)
    assert "error" in asyncio.run(_whatsapp_checkout_link({}, ctx))


def test_messenger_addendum_currency_and_routes_to_whatsapp():
    from app.agent.runtime import _meta_addendum
    # Messenger/IG default to USD (no phone → not +254); route checkout to WhatsApp.
    usd = _meta_addendum().lower()
    assert "usd" in usd and "whatsapp" in usd and "convert" in usd
    # A Kenyan-context caller (KES) is quoted in shillings instead.
    kes = _meta_addendum("KES").lower()
    assert "kes" in kes and "whatsapp" in kes


def test_messenger_addendum_closes_the_whole_order_in_thread():
    """The whole sale happens in Messenger/IG — cart, phone, order, payment —
    the same flow as WhatsApp. The link is a fallback, not the plan."""
    from app.agent.runtime import _meta_addendum
    p = _meta_addendum()
    assert "CLOSE THE SALE RIGHT HERE" in p
    assert "update_cart" in p and "`create_order`" in p        # builds + places the order
    assert "THE PHONE IS WHAT MAKES THE ORDER REAL" in p       # phone gates the order
    assert "capture_contact" in p
    assert "Do NOT push them to WhatsApp" in p
    assert "fallback, not the plan" in p
    # payment must DEFER to the country rule — never blanket-send the M-Pesa link
    assert "follows the PAYMENT rule above" in p
    assert "Never send a Kenyan M-Pesa link to a customer outside Kenya" in p


def test_public_comment_addendum_sells_on_the_thread():
    """The comment thread IS the shop (owner, 2026-08-10): the reply sells and
    closes right there — it must NOT deflect to the inbox, and never links."""
    from app.agent.runtime import _public_comment_addendum
    p = _public_comment_addendum()
    assert "warm, human" in p.lower()
    assert "THE THREAD IS THE SHOP" in p
    assert "is a lost sale" in p                 # 'DM us for the price' named as the failure
    assert "never ask for a phone number" in p.lower()   # public privacy stays
    assert "NEVER WRITE A LINK" in p
    # named concretely — "no link" alone was not enough to stop it
    assert "https://" in p and "bethanyhouse.co.ke" in p and "bare domain" in p
    # and it must say WHY, so the rule survives a future prompt edit
    assert "reach" in p


def test_comment_public_reply_stands_alone_and_sells():
    """An answered comment IS the sale — no nudge appended, DM or not. A URL in
    none of the paths, ever."""
    from app.agent import runtime as rt
    answer = "This purple cope is $150, made to your size."

    # The answer stands alone whether or not the supporting DM landed —
    # appending "DM us" under a selling reply reads as a brush-off.
    got = rt._comment_public_reply(answer, True, " Jane", "seed1")
    assert got == answer
    got2 = rt._comment_public_reply(answer, False, " Jane", "seed1")
    assert got2 == answer
    assert "wa.me" not in got and "http" not in got

    # No answer at all → a warm light invite (no crash, non-empty)
    got3 = rt._comment_public_reply("", False, " Jane", "seed1")
    assert got3.strip() and "{name}" not in got3 and "http" not in got3


def test_capture_schedules_agent_reply_only_when_enabled(monkeypatch):
    calls = []

    async def fake_person(db, channel, external_id, **kw):
        return types.SimpleNamespace(person_id="p")

    async def fake_conv(db, channel, external_id, **kw):
        return _FakeConv()

    async def fake_sched(redis, channel, external_id, text, dedup_id=None, page_id=None,
                         media=None, **_kw):
        calls.append((channel, external_id, text, dedup_id, media))

    monkeypatch.setattr("app.services.identity.resolve_or_create_person", fake_person)
    monkeypatch.setattr("app.services.channel.get_or_create_conversation", fake_conv)
    monkeypatch.setattr("app.services.meta_media.schedule_media_rehost", lambda *a, **kw: None)
    import app.agent.runtime as rt
    monkeypatch.setattr(rt, "schedule_meta_reply", fake_sched)

    cdn = "https://scontent.xx.fbcdn.net/v/t1/photo.jpg?oh=sig"
    payload = {"object": "page", "entry": [{"messaging": [
        {"sender": {"id": "PSID_1"}, "message": {"mid": "m1", "text": "how much for a cassock?"}},
        {"sender": {"id": "PSID_2"}, "message": {"mid": "m2", "attachments": [{"type": "image"}]}},  # no URL → nothing to act on
        {"sender": {"id": "PSID_3"}, "message": {"mid": "m3", "attachments": [
            {"type": "image", "payload": {"url": cdn}}]}},                    # image-only → VISION turn
    ]}]}

    # disabled (default) → no agent reply
    monkeypatch.setattr(settings, "meta_agent_reply", False, raising=False)
    asyncio.run(mw._capture_events(_FakeDB(), "messenger", payload))
    assert calls == []

    # enabled → the text turn replies, and the photo-only turn replies WITH the image
    monkeypatch.setattr(settings, "meta_agent_reply", True, raising=False)
    asyncio.run(mw._capture_events(_FakeDB(), "messenger", payload))
    assert calls == [
        ("messenger", "PSID_1", "how much for a cassock?", "m1", None),
        ("messenger", "PSID_3", "", "m3", {"type": "image", "url": cdn, "caption": ""}),
    ]


# ── Facebook/Instagram comment engagement ────────────────────────────────────

def test_parse_comment_feed_and_instagram_and_ignores_noise():
    feed = mw._parse_comment({"field": "feed", "value": {
        "item": "comment", "verb": "add", "comment_id": "c1", "message": "How much?",
        "from": {"id": "U1", "name": "Jane Doe"}, "post_id": "P1"}})
    assert feed["comment_id"] == "c1" and feed["from_id"] == "U1"
    assert feed["post_id"] == "P1" and feed["from_name"] == "Jane Doe"

    ig = mw._parse_comment({"field": "comments", "value": {
        "id": "ig1", "text": "Price?", "from": {"id": "IG1", "username": "jane"},
        "media": {"id": "M1"}}})
    assert ig["comment_id"] == "ig1" and ig["from_id"] == "IG1" and ig["post_id"] == "M1"

    # likes, edits/removes, and non-comment fields are ignored
    assert mw._parse_comment({"field": "feed", "value": {"item": "like", "verb": "add"}}) is None
    assert mw._parse_comment({"field": "feed", "value": {
        "item": "comment", "verb": "remove", "comment_id": "c"}}) is None
    assert mw._parse_comment({"field": "reactions", "value": {}}) is None


def test_comment_capture_is_inert_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "meta_comment_reply", False, raising=False)
    scheduled = []
    import app.agent.runtime as rt
    monkeypatch.setattr(rt, "schedule_comment_engage",
                        lambda *a, **k: scheduled.append(a), raising=False)
    payload = {"entry": [{"changes": [{"field": "feed", "value": {
        "item": "comment", "verb": "add", "comment_id": "c1", "message": "hi",
        "from": {"id": "U1"}}}]}]}
    asyncio.run(mw._capture_comment_events(_FakeDB(), "messenger", payload))
    assert scheduled == []


def test_comment_capture_schedules_and_skips_own_page(monkeypatch):
    calls = {}
    _patch(monkeypatch, calls)
    monkeypatch.setattr(settings, "meta_comment_reply", True, raising=False)
    monkeypatch.setattr(settings, "meta_page_id", "PAGE1", raising=False)
    scheduled = []
    import app.agent.runtime as rt
    monkeypatch.setattr(rt, "schedule_comment_engage",
                        lambda redis, channel, c, own: scheduled.append((channel, c["comment_id"], c["from_id"])),
                        raising=False)
    payload = {"entry": [{"changes": [
        {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "c1",
                                    "message": "How much for a cassock?",
                                    "from": {"id": "U1", "name": "Jane"}, "post_id": "P1"}},
        {"field": "feed", "value": {"item": "comment", "verb": "add", "comment_id": "c2",
                                    "message": "our own reply", "from": {"id": "PAGE1"},
                                    "post_id": "P1"}},   # our page → must be skipped
    ]}]}
    asyncio.run(mw._capture_comment_events(_FakeDB(), "messenger", payload))
    # Facebook Page comments get their own "facebook" channel (not "messenger").
    assert scheduled == [("facebook", "c1", "U1")]   # only the customer's comment
    assert calls["convs"] == [("facebook", "U1")]
    assert calls["persons"] == [("facebook", "U1", "facebook_comment")]


def test_instagram_comments_stay_on_instagram_channel(monkeypatch):
    calls = {}
    _patch(monkeypatch, calls)
    monkeypatch.setattr(settings, "meta_comment_reply", True, raising=False)
    monkeypatch.setattr(settings, "meta_page_id", "PAGE1", raising=False)
    scheduled = []
    import app.agent.runtime as rt
    monkeypatch.setattr(rt, "schedule_comment_engage",
                        lambda redis, channel, c, own: scheduled.append((channel, c["comment_id"])),
                        raising=False)
    payload = {"entry": [{"changes": [
        {"field": "comments", "value": {"id": "ig1", "text": "how much?",
                                        "from": {"id": "IG1", "username": "jo"},
                                        "media": {"id": "M1"}}},
    ]}]}
    asyncio.run(mw._capture_comment_events(_FakeDB(), "instagram", payload))
    assert scheduled == [("instagram", "ig1")]
    assert calls["convs"] == [("instagram", "IG1")]


def test_per_page_token_routing(monkeypatch):
    """A page listed in META_PAGE_TOKENS replies with its OWN token; unknown pages
    fall back to the global META_PAGE_TOKEN (single-token setups unchanged)."""
    from app.services.meta_send import token_for_page
    monkeypatch.setattr(settings, "meta_page_token", "GLOBAL", raising=False)
    monkeypatch.setattr(settings, "meta_page_tokens",
                        "1556733441275467:TOK_BH, 103756315006608:TOK_EXEC", raising=False)
    assert token_for_page("1556733441275467") == "TOK_BH"
    assert token_for_page("103756315006608") == "TOK_EXEC"      # Executive page
    assert token_for_page("999") == "GLOBAL"                    # unknown → fallback
    assert token_for_page(None) == "GLOBAL"
    monkeypatch.setattr(settings, "meta_page_tokens", "", raising=False)
    assert token_for_page("1556733441275467") == "GLOBAL"       # map unset → fallback


def test_capture_stamps_owning_page_on_identity(monkeypatch):
    """The webhook stamps entry.id (the owning page) into the identity's
    raw_profile so replies can pick that page's token later."""
    calls = {}

    async def fake_person(db, channel, external_id, **kw):
        calls.setdefault("raw", []).append(kw.get("raw_profile") or {})
        return types.SimpleNamespace(person_id="p")

    async def fake_conv(db, channel, external_id, **kw):
        return _FakeConv()

    monkeypatch.setattr("app.services.identity.resolve_or_create_person", fake_person)
    monkeypatch.setattr("app.services.channel.get_or_create_conversation", fake_conv)
    payload = {"object": "page", "entry": [{"id": "103756315006608", "messaging": [
        {"sender": {"id": "PSID_X"}, "message": {"mid": "mX", "text": "hi"}},
    ]}]}
    asyncio.run(mw._capture_events(_FakeDB(), "messenger", payload))
    assert calls["raw"][0].get("page_id") == "103756315006608"


def test_capture_contact_location_sets_country(monkeypatch):
    """MSG customer says where they are → the profile gets the country code,
    name and flag (from their words; a shared phone prefix would overwrite)."""
    import uuid as _uuid
    from app.agent.tools import run_tool, ToolContext
    from app.models.person import Person

    person = Person(display_name=None, state={})
    person.id = _uuid.uuid4()
    ident = types.SimpleNamespace(person_id=person.id, channel="messenger",
                                  external_id="PSID_9", display_name=None,
                                  raw_profile={})

    class _DB:
        async def execute(self, stmt):
            # identity select → ident; any User select → none (a person may own
            # several user rows after a merge, so user reads go through scalars())
            hit = ident if "identities" in str(stmt) else None
            items = [hit] if hit is not None else []
            return types.SimpleNamespace(
                scalar_one_or_none=lambda: hit,
                scalars=lambda: types.SimpleNamespace(all=lambda: items,
                                                      first=lambda: hit))
        async def get(self, model, pk): return person
        async def commit(self): pass

    ctx = ToolContext(db=_DB(), redis=None, wa_id="PSID_9", channel="messenger", currency="USD")
    out = asyncio.run(run_tool("capture_contact",
                               {"location": "Kampala, Uganda"}, ctx))
    assert out["ok"] and out["country"] == "Uganda"
    assert person.state["country_iso"] == "UG"
    assert person.state["flag_url"].endswith("/ug.svg")


def test_public_cta_resolves_product_from_the_post_caption(monkeypatch):
    """A comment that never names the product ("where is the shop?") must still
    get a storefront product link — resolved from the POST's caption."""
    import app.agent.runtime as rt
    import app.database as adb

    class _CM:
        async def __aenter__(self): return object()
        async def __aexit__(self, *a): return False
    monkeypatch.setattr(adb, "AsyncSessionLocal", lambda: _CM())

    # The shelf the caption is read against — faked: this test used to call
    # the LIVE hub for the catalogue and went red whenever the hub was down
    # for the CI runner (a 502 on 2026-09-22), which is no test of the code.
    async def fake_catalog(db, redis):
        return [{"name": "Cope — Complete Set", "slug": "cope-complete-set", "hub_product_id": 7,
                 "price": 45000, "price_usd": 450, "aliases": [], "images": [], "description": ""},
                {"name": "Purple Red Cope", "slug": "purple-red-cope", "hub_product_id": 8,
                 "price": 15000, "price_usd": 150, "aliases": [], "images": [], "description": ""}]
    monkeypatch.setattr("app.services.messaging.catalog_items", fake_catalog)

    calls = []
    async def fake_run_tool(name, args, ctx):
        calls.append((name, args["query"]))
        ctx.seen_products.append({"name": "Cope Complete Set",
                                  "slug": "cope-complete-set"})
        return {"count": 1}
    monkeypatch.setattr(rt, "run_tool", fake_run_tool)

    sink: list = []
    asyncio.run(rt._resolve_post_product(
        None, "messenger", "PSID1",
        {"title": "Cope complete set — beautiful purple, made to order in Nairobi "
                  "and shipped worldwide, order today"},
        sink))
    assert calls and calls[0][0] == "search_catalog"
    assert len(calls[0][1].split()) <= 8                 # trimmed caption query
    assert sink and sink[0]["slug"] == "cope-complete-set"

    # No caption → no search, no crash.
    calls.clear()
    asyncio.run(rt._resolve_post_product(None, "messenger", "PSID1", {}, sink))
    assert calls == []
