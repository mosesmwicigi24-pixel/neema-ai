"""A COMMENT HANDED TO THE TEAM RINGS THE TEAM (owner, 2026-10-05: "notify on
comments too").

Public-comment hand-offs were only a silent flag: 12 in a week, none answered.
Now the flag is kept AND one `draft_ready` notification goes to every agent
(web + Android ring it) — while the thread stays in AI mode, because muting
Neema on a public thread once left complaints with one apology and silence
(see _route_comment_to_human). A grave complaint still rings once, through
record_escalation, never twice.
"""
import asyncio
import json
import types
import uuid

import pytest
import sqlalchemy as sa

from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401

pytestmark = pytest.mark.skipif(not _sync_url() or not _reachable(_sync_url()),
                                reason="needs a reachable Postgres (CI migrations job / Docker harness)")

PSID = "1750000000000001_2290000000000001"
ASK = "How much is the set?"


class _Redis:
    def __init__(self):
        self.published: list = []

    async def publish(self, channel, payload):
        self.published.append((channel, json.loads(payload)))


@pytest.fixture
def rig(fresh_db, monkeypatch):  # noqa: F811
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    import app.database as database
    from app.agent import runtime as rt
    eng = sa.create_engine(fresh_db)
    with eng.begin() as c:
        c.execute(sa.text("TRUNCATE intercepts, conversations CASCADE"))
    eng.dispose()
    url = fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
    maker = async_sessionmaker(create_async_engine(url, poolclass=NullPool),
                               class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", maker)

    async def conv():
        from app.models.conversation import Conversation
        async with maker() as db:
            c = Conversation(id=uuid.uuid4(), channel="facebook", external_id=PSID)
            db.add(c)
            await db.commit()
            return c.id
    return types.SimpleNamespace(maker=maker, rt=rt, conv_id=asyncio.run(conv()), redis=_Redis())


def _route(rig, **kw):
    asyncio.run(rig.rt._route_comment_to_human("facebook", PSID, ASK, redis=rig.redis, **kw))


def _state(rig):
    async def go():
        from app.models.conversation import Conversation
        from app.models.intercept import Intercept
        async with rig.maker() as db:
            c = await db.get(Conversation, rig.conv_id)
            flags = (await db.execute(sa.select(Intercept).where(
                Intercept.conversation_id == rig.conv_id))).scalars().all()
            return c.intercept_mode.value, flags
    return asyncio.run(go())


def _bells(rig):
    return [p for ch, p in rig.redis.published if ch == "ws:channel:agents:all"
            and p.get("type") == "draft_ready"]


def test_a_comment_handed_to_the_team_rings_the_team_and_neema_stays_on(rig):
    _route(rig, kind="question", severity=0, ask="a price", answered="",
           issues=["they asked for a set; 'Golden Communion Tray' is a tray"])
    mode, flags = _state(rig)
    assert mode == "ai"                                   # Neema not muted on the public thread
    assert len(flags) == 1 and flags[0].action.value == "flag"
    bells = _bells(rig)
    assert len(bells) == 1
    assert bells[0]["conv_id"] == str(rig.conv_id) and bells[0]["wa_id"] == PSID
    assert bells[0]["title"] == "Facebook comment needs you"
    assert bells[0]["body"].startswith("\u201cHow much is the set?\u201d")
    assert "is a tray" in bells[0]["body"] and len(bells[0]["body"]) <= 200
    # no draft card on a public thread
    assert not [p for ch, p in rig.redis.published if p.get("type") == "ai_draft_ready"]


def test_a_grave_complaint_rings_once_through_the_escalation_not_twice(rig, monkeypatch):
    import app.services.conversation as convsvc
    calls = []

    async def fake_escalation(db, conv_id, note, redis=None):
        calls.append(note)
    monkeypatch.setattr(convsvc, "record_escalation", fake_escalation)
    _route(rig, kind="complaint", severity=2)
    assert len(calls) == 1 and _bells(rig) == []


def test_without_redis_the_flag_is_still_kept(rig):
    asyncio.run(rig.rt._route_comment_to_human("facebook", PSID, ASK, kind="question",
                                               severity=0, redis=None))
    mode, flags = _state(rig)
    assert mode == "ai" and len(flags) == 1


@pytest.mark.parametrize("edit_arrives_before_save", [False, True])
def test_facebook_reply_edits_follow_the_provider_id_page_and_parent(rig, monkeypatch, edit_arrives_before_save):
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import facebook_reply_edits as edits
    from app.services.messaging import save_outbound_channel_message

    page, parent, reply = "111", "222_333", "222_444"

    class PendingEdits:
        items = {}

        async def get(self, key):
            return self.items.get(key)

        async def set(self, key, value, ex=None):
            self.items[key] = value

        async def publish(self, key, value):
            return 1

    async def authoritative(page_id, parent_id, reply_id):
        assert (page_id, parent_id, reply_id) == (page, parent, reply)
        return "Golden Communion Tray costs USD 220 or KES 22,000."

    monkeypatch.setattr(edits, "_current_text", authoritative)
    redis = PendingEdits()

    async def webhook(*, page_id=page, parent_id=parent):
        async with rig.maker() as db:
            await edits.capture(db, redis, {"object": "page", "entry": [{"id": page_id, "changes": [
                {"field": "feed", "value": {"item": "comment", "verb": "edited", "comment_id": reply,
                                             "parent_id": parent_id, "post_id": "111_222",
                                             "from": {"id": page_id}, "message": "earlier edit"}}
            ]}]}, {page, "555"})

    async def run():
        _legacy_text = "An old reply has no provider ID."
        async with rig.maker() as db:
            db.add(Message(channel="facebook", external_id=PSID, conversation_id=rig.conv_id,
                           direction=MsgDirection.outbound, sender=MsgSender.ai,
                           comment_context={"reply_to": parent}, text=_legacy_text))
            await db.commit()
        if edit_arrives_before_save:
            await webhook()
        async with rig.maker() as db:
            await save_outbound_channel_message(db, redis, "facebook", PSID, "Silver set costs USD 360.",
                                                reply_to_comment_id=parent, provider_reply_id=reply, page_id=page)
            body = (await db.execute(sa.select(Message.text).where(Message.waba_msg_id == reply))).scalar_one()
            assert ("Golden Communion Tray" in body) == edit_arrives_before_save
        await webhook(page_id="555")
        await webhook(parent_id="222_999")
        await webhook()
        await webhook()
        async with rig.maker() as db:
            messages = (await db.execute(sa.select(Message).where(Message.conversation_id == rig.conv_id))).scalars().all()
            assert {m.waba_msg_id: m.text for m in messages} == {
                None: _legacy_text, reply: "Golden Communion Tray costs USD 220 or KES 22,000."}

    asyncio.run(run())


@pytest.mark.parametrize("outcome", ["accepted", "failed", "unknown", "interrupted"])
def test_private_reply_is_durable_and_only_exposed_to_staff(rig, monkeypatch, outcome):
    from app.models.message import Message, MsgDirection, MsgSender
    from app.routers.admin import _private_replies_for_page, _shape_messages_into
    from app.services import comment_ledger as ledger, comment_private_replies as private, meta_send
    from app.services.messaging import SendOutcomeUnknown

    cid, page, recipient = "333_444", "111", "900"
    original = "Bạn muốn đặt món nào ạ?\nBạn đang ở thành phố và quốc gia nào ạ?"
    sent = []

    async def send(comment_id, body, **kwargs):
        sent.append((comment_id, body))
        if outcome == "failed":
            raise RuntimeError("Meta refused")
        if outcome == "unknown":
            raise SendOutcomeUnknown("Connection closed after write")
        return {"recipient_id": recipient, "message_id": "mid.001"}

    async def go():
        async with rig.maker() as db, db.begin():
            db.add(Message(channel="facebook", external_id=PSID, conversation_id=rig.conv_id,
                           direction=MsgDirection.inbound, sender=MsgSender.user, text=ASK,
                           waba_msg_id=cid, raw_meta={ledger.KEY: ledger.opening({"111"}, page)}))
        if outcome == "interrupted":
            assert await private.reserve(PSID, cid, page, original) == (True, None)
        elif outcome == "accepted":
            assert await private.send_for_comment("facebook", PSID, cid, page, original)
        else:
            with pytest.raises(RuntimeError):
                await private.send_for_comment("facebook", PSID, cid, page, original)

        await ledger.mark("facebook", PSID, [cid], state=ledger.RESOLVED)
        replayed = await private.send_for_comment("facebook", PSID, cid, page, "new draft")
        assert replayed == (outcome == "accepted")
        assert sent == ([] if outcome == "interrupted" else [(cid, original)])

        async with rig.maker() as db:
            source = (await db.execute(sa.select(Message).where(Message.waba_msg_id == cid))).scalar_one()
            assert source.raw_meta[ledger.KEY]["state"] == ledger.RESOLVED
            if outcome == "accepted":
                assert source.raw_meta[private.KEY]["message_id"] == "mid.001"
            staff = types.SimpleNamespace(is_superuser=True)
            outsider = types.SimpleNamespace(is_superuser=False, role="none", id=uuid.uuid4())
            reply = Message(id=uuid.uuid4(), channel="facebook", external_id=PSID,
                            conversation_id=rig.conv_id, direction=MsgDirection.outbound,
                            sender=MsgSender.ai, text="Public answer", comment_context={"reply_to": cid})
            # Older source comments must still be reachable from the public reply's page.
            allowed, _ = await _private_replies_for_page(db, staff, rig.conv_id, [reply])
            denied, _ = await _private_replies_for_page(db, outsider, rig.conv_id, [source, reply])
            shaped = []
            _shape_messages_into(shaped, [source, reply], {}, denied)
            assert not denied and all("private_reply" not in item for item in shaped)
            assert private.KEY not in (shaped[0]["meta"] or {})
            preview = allowed[str(reply.id)]
            assert preview["text"] == original
            assert preview["status"] == ("unknown" if outcome == "interrupted" else outcome)
            assert preview["thread_url"] is None  # Page-scoped recipient IDs are never deep links.
            if outcome == "accepted":
                assert preview["messenger_conversation_id"]
                assert preview["page_inbox_url"].endswith("/messenger?asset_id=111")
                source.raw_meta[private.KEY]["verified_business_thread_url"] = (
                    "https://business.facebook.com/latest/inbox/all?asset_id=111"
                    "&mailbox_id=111&selected_item_id=789&thread_type=FB_MESSAGE")
                verified = private.staff_view(source)
                assert "selected_item_id=789" in verified["thread_url"]
                assert "selected_item_id=900" not in verified["thread_url"]
                source.raw_meta[private.KEY]["verified_business_thread_url"] = verified["thread_url"].replace(
                    "asset_id=111", "asset_id=999")
                assert private.staff_view(source)["thread_url"] is None
            else:
                assert preview["messenger_conversation_id"] is None and preview["page_inbox_url"] is None

    monkeypatch.setattr(meta_send, "send_private_reply", send)
    asyncio.run(go())


def test_private_reply_translation_is_cached_on_the_audit_and_never_broadcast(rig, monkeypatch):
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import comment_private_replies as private, translate

    vi, en = "Bạn đang ở thành phố và quốc gia nào ạ?", "Which city and country are you in?"
    cid = "778_889"
    message_id = uuid.uuid4()
    messages_given = []

    class Translator:
        async def complete(self, *, system, messages, tools):
            messages_given.extend(json.loads(messages[0]["content"]))
            return types.SimpleNamespace(text=json.dumps([{"i": 0, "lang": "Vietnamese", "en": en}]),
                                         usage={})

    async def enabled(redis):
        return True

    async def go():
        async with rig.maker() as db, db.begin():
            db.add(Message(id=message_id, channel="facebook", external_id=PSID, conversation_id=rig.conv_id,
                           direction=MsgDirection.inbound, sender=MsgSender.user, text=ASK, waba_msg_id=cid,
                           raw_meta={private.KEY: {"status": "accepted", "text": vi}}))
        await translate._translate_thread(None, str(rig.conv_id), [], private_ids=[str(message_id)])
        async with rig.maker() as db:
            source = await db.get(Message, message_id)
            preview = private.staff_view(source)
            assert preview["text"] == vi and preview["translation"] == en
            assert source.translated_text is None and not translate.private_candidate(source)
        assert messages_given == [{"i": 0, "t": vi}]

    monkeypatch.setattr(translate, "switch_is_on", enabled)
    monkeypatch.setattr(rig.rt, "build_llm", lambda **_: Translator())
    asyncio.run(go())


def test_messenger_continues_the_exact_private_quote_through_price_and_selection(rig, monkeypatch):
    from app.models.conversation import Conversation
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import agent_health, comment_private_replies as private, meta_send, messaging
    from app.services.private_reply_choices import KEY, context_for_turn, quoted_choices
    from app.routers.admin import _private_replies_for_page

    page, recipient, cid = "111", "999", "222_333"
    tray = {"name": "Golden Communion Tray", "slug": "golden-communion-tray"}
    chalice = {"name": "Golden Chalice Cup", "slug": "golden-chalice-cup"}
    body = "- Golden Communion Tray: $220\n- Golden Chalice Cup: $420\nWhich one would you like?"
    sent, targets, history_reads = [], [], []

    async def accept(*args, **kwargs):
        return {"recipient_id": recipient, "message_id": "mid.private-opening"}

    async def sent_to(channel, target, text, **kw):
        assert (channel, target, kw["page_id"]) == ("messenger", recipient, page)
        sent.append(text)
        return f"mid.quote-turn.{len(sent)}"

    async def allowed(*args, **kwargs):
        return True

    async def ignore(*args, **kwargs):
        pass

    async def catalogue(db, redis):
        return [chalice, tray]

    async def link(redis, channel, ext, product, *, selected=False):
        assert selected is True
        targets.append(product["slug"])
        return f"https://bethanyhouse.co.ke/product/{product['slug']}"

    async def model(db, redis, **kw):
        seen = {}
        history = await rig.rt._history(db, recipient, channel="messenger", seen=seen,
                                        exclude_ids=kw["inbound_ids"])
        history_reads.append(history)
        assert seen[KEY]["offer"] == body
        context_for_turn(seen, kw["meta_page_id"], kw["user_text"], kw["turn_facts"])
        return "The tray is USD 220.\nOrder here: https://bethanyhouse.co.ke/product/golden-chalice-cup"

    async def go():
        async with rig.maker() as db, db.begin():
            db.add(Message(channel="facebook", external_id=PSID, conversation_id=rig.conv_id,
                           direction=MsgDirection.inbound, sender=MsgSender.user, text=ASK,
                           waba_msg_id=cid))
        # Deliberately pass the products in a different order from the offer.
        quote = quoted_choices(body, [chalice, tray])
        assert await private.send_for_comment("facebook", PSID, cid, page, body, quote=quote)
        # Replaying the same accepted source cannot create a second opening.
        assert await private.send_for_comment("facebook", PSID, cid, page, "Different draft", quote=quote)
        async with rig.maker() as db:
            dm = (await db.execute(sa.select(Conversation).where(
                Conversation.external_id == recipient, Conversation.channel == "messenger"))).scalar_one()
            source = (await db.execute(sa.select(Message).where(Message.waba_msg_id == cid))).scalar_one()
            staff = types.SimpleNamespace(is_superuser=True)
            views, _ = await _private_replies_for_page(db, staff, rig.conv_id, [source])
            assert views[str(source.id)]["messenger_conversation_id"] == str(dm.id)
            assert views[str(source.id)]["thread_url"] is None
            assert (await db.execute(sa.select(Message).where(
                Message.conversation_id == dm.id, Message.direction == MsgDirection.inbound
            ))).scalars().all() == []
        for text in ("price before deciding", "the first one"):
            inbound_id = uuid.uuid4()
            async with rig.maker() as db, db.begin():
                db.add(Message(id=inbound_id, channel="messenger", external_id=recipient,
                               conversation_id=dm.id, direction=MsgDirection.inbound,
                               sender=MsgSender.user, text=text))
            assert await rig.rt._run_and_send_meta(None, "messenger", recipient, text, page,
                                                  inbound_ids=[str(inbound_id)])
            if text == "price before deciding":
                assert "USD 220" in sent[0] and "http" not in sent[0] and targets == []
        assert history_reads[0] == []  # Provider transcript still starts with a user turn.
        assert targets == [tray["slug"]]
        assert sent[1].count("https://") == 1 and sent[1].endswith("/product/golden-communion-tray")
        async with rig.maker() as db:
            rows = (await db.execute(sa.select(Message).where(
                Message.channel == "messenger", Message.external_id == recipient,
                Message.direction == MsgDirection.outbound).order_by(Message.created_at))).scalars().all()
            assert len(rows) == 3
            assert rows[0].text == body and rows[0].raw_meta[KEY]["options"][0] == tray
            assert rows[1].raw_meta[KEY]["ordered"] and KEY not in rows[2].raw_meta
            assert rows[1].waba_msg_id == "mid.quote-turn.1"
            assert rows[2].waba_msg_id == "mid.quote-turn.2"
            assert rows[2].raw_meta["provider_message_id"] == "mid.quote-turn.2"
            assert rows[2].raw_meta["delivery"]["status"] == "sent"

    monkeypatch.setattr(meta_send, "send_private_reply", accept)
    monkeypatch.setattr(meta_send, "send_to_channel", sent_to)
    monkeypatch.setattr(meta_send, "send_typing_on", ignore)
    monkeypatch.setattr(messaging, "catalog_items", catalogue)
    monkeypatch.setattr(agent_health, "record_turn_success", ignore)
    monkeypatch.setattr(rig.rt, "run_turn", model)
    monkeypatch.setattr(rig.rt, "build_llm", lambda **kw: object())
    monkeypatch.setattr(rig.rt, "_storefront_product_link", link)
    monkeypatch.setattr(rig.rt, "_still_ai", allowed)
    monkeypatch.setattr(rig.rt, "mark_closer_answered", ignore)
    asyncio.run(go())
