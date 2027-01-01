"""Offline parity scenarios with fictional contacts, Graph responses and database rows."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from app.core.config import settings
from app.models.conversation import Conversation
from app.models.message import Message, MsgDirection, MsgSender
from app.models.person import Person
from app.services import conversation, messaging, meta_send, welcome_contact
from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401


@pytest.mark.parametrize("saved,inbound,expected", [
    ("ar", "Hi", "احفظ"), ("fr", "Hello", "Enregistrez"),
    ("pt-BR", "Hello", "Guarde"), ("sw", "Hi", "Hifadhi"),
    ("en", "Sawa", "Save"), ("hi-IN", "Okay", "उत्पादों"),
    ("am", "Yes", "ስለ"), ("es", "Hello", "Guarde"),
    ("vi", "Yes", "Vui lòng"), ("fil", "Hi", "I-save"),
    (None, "السلام عليكم", "احفظ"), (None, "Praise God", "Save"),
])
def test_welcome_note_uses_established_preference_or_inbound_language(saved, inbound, expected):
    assert welcome_contact.save_note(saved, inbound).startswith(expected)


def test_unknown_saved_language_does_not_add_english_footer():
    assert welcome_contact.save_note("zh", "Hi") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["messenger", "instagram"])
async def test_normal_dispatch_returns_meta_message_id(monkeypatch, channel):
    graph = AsyncMock(return_value={"message_id": "fictional-provider-id"})
    monkeypatch.setattr(meta_send, "_graph_post", graph)
    got = await meta_send.send_to_channel(channel, "fictional-recipient", "Reply", page_id="page-a")
    assert got == "fictional-provider-id"
    assert graph.await_args.kwargs["page_id"] == "page-a"
    assert graph.await_args.args[1]["messaging_type"] == "RESPONSE"


@pytest.mark.asyncio
async def test_success_without_provider_id_is_unconfirmed(monkeypatch):
    monkeypatch.setattr(meta_send, "_graph_post", AsyncMock(return_value={}))
    got = await meta_send.send_to_channel("messenger", "fictional-recipient", "Reply", page_id="page-a")
    assert got is None
    assert messaging.meta_delivery_metadata("page-a", got)["delivery"]["status"] == "unknown"


@pytest.mark.parametrize("value,expected", [
    ("mid.valid", "mid.valid"), ({"message_id": "m_out", "recipient_id": "fictional-contact"}, "m_out"),
    ({"id": "not-the-documented-field"}, None), ({"message_id": 123}, None),
    (123, None), ({"message_id": {"unexpected": "m_out"}}, None),
    ("", None), (" contains whitespace ", None), ("x" * 101, "x" * 101), ("x" * 513, None),
    ({"message_id": "\x00invalid"}, None),
])
def test_provider_message_id_is_validated_before_acceptance_or_persistence(value, expected):
    assert messaging.normalize_provider_message_id(value) == expected
    assert messaging.legacy_provider_message_id(value) == (expected if expected and len(expected) <= 100 else None)
    meta = messaging.meta_delivery_metadata("page-a", value, {"delivery": {"status": "sent"}})
    assert meta.get("provider_message_id") == expected
    assert meta["delivery"]["status"] == ("sent" if expected else "unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [True, False])
async def test_caption_failure_preserves_attachment_identity(monkeypatch, unknown):
    error = messaging.SendOutcomeUnknown("caption timeout") if unknown else RuntimeError("caption rejected")
    graph = AsyncMock(side_effect=[{"message_id": "photo-id"}, error])
    monkeypatch.setattr(meta_send, "_graph_post", graph)
    with pytest.raises(meta_send.MetaCaptionFailure) as caught:
        await meta_send.send_meta_media("fictional-id", "image", "https://example.invalid/photo.jpg", "Caption", "page-a")
    assert caught.value.provider_id == "photo-id"
    assert caught.value.caption_unknown is unknown
    assert graph.await_count == 2
    assert "attachment" in graph.await_args_list[0].args[1]["message"]
    assert graph.await_args_list[1].args[1]["message"] == {"text": "Caption"}


@pytest.mark.asyncio
async def test_attachment_failure_does_not_send_caption(monkeypatch):
    graph = AsyncMock(side_effect=RuntimeError("media rejected"))
    monkeypatch.setattr(meta_send, "_graph_post", graph)
    with pytest.raises(RuntimeError, match="media rejected"):
        await meta_send.send_meta_media("fictional-id", "image", "https://example.invalid/photo.jpg", "Caption")
    assert graph.await_count == 1


@pytest.mark.asyncio
async def test_meta_token_and_provider_error_detail_not_exposed(monkeypatch):
    monkeypatch.setattr(meta_send, "token_for_page", lambda page: "fictional-token-secret")
    monkeypatch.setattr(meta_send, "_HUMAN_AGENT_DENIED_UNTIL", {})
    monkeypatch.setattr(meta_send, "_running_redis", lambda: None)
    response = httpx.Response(400, json={"error": {"code": 100, "error_subcode": 2018276,
        "message": "HUMAN_AGENT requires approval and contains fictional-token-secret"}})
    client = SimpleNamespace(post=AsyncMock(return_value=response))
    class FakeHttp:
        async def __aenter__(self): return client
        async def __aexit__(self, *args): pass
    monkeypatch.setattr(httpx, "AsyncClient", FakeHttp)
    with pytest.raises(meta_send.MetaSendError, match="HUMAN_AGENT") as caught:
        await meta_send.send_meta_message("fake", "Reply", page_id="page-a", human_agent=True)
    assert "fictional-token-secret" not in str(caught.value)
    assert meta_send.human_agent_refused("page-a")
    assert not meta_send.human_agent_refused("page-b")


@pytest.mark.asyncio
async def test_provider_approval_denial_is_shared_across_api_workers(monkeypatch):
    cache = {}
    async def set_value(key, value, *, ex):
        assert ex == 300
        cache[key] = value
    async def get_value(key):
        return cache.get(key)
    monkeypatch.setattr(meta_send, "_running_redis", lambda: SimpleNamespace(set=set_value, get=get_value))
    monkeypatch.setattr(meta_send, "_HUMAN_AGENT_DENIED_UNTIL", {})
    await meta_send._remember_human_agent_refusal("page-a")
    meta_send._HUMAN_AGENT_DENIED_UNTIL.clear()  # a second process has no local cache
    assert await meta_send.shared_human_agent_refused("page-a")
    assert not await meta_send.shared_human_agent_refused("page-b")


@pytest.mark.asyncio
@pytest.mark.parametrize("age,approval,denied,expected", [
    (23.9, True, False, "open"), (25, True, False, "human_agent"),
    (25, False, False, "closed"), (25, True, True, "closed"),
    (169, True, False, "closed"), (23, True, True, "open"),
])
async def test_meta_window_agrees_with_provider_refusal(monkeypatch, age, approval, denied, expected):
    monkeypatch.setattr(settings, "meta_human_agent_approved", approval)
    monkeypatch.setattr(conversation, "_latest_inbound", AsyncMock(return_value=SimpleNamespace(
        created_at=datetime.now(timezone.utc) - timedelta(hours=age))))
    monkeypatch.setattr(meta_send, "page_of_contact", AsyncMock(return_value="fake-page"))
    monkeypatch.setattr(meta_send, "shared_human_agent_refused", AsyncMock(side_effect=lambda page: denied and page == "fake-page"))
    got = await conversation.messaging_window(None, SimpleNamespace(id="conv", external_id="contact", wa_id=None, channel="messenger"))
    assert got["mode"] == expected


@pytest.mark.asyncio
async def test_closed_messenger_thread_never_leaks_reply_to_old_public_comment(monkeypatch):
    monkeypatch.setattr(conversation, "_latest_inbound", AsyncMock(return_value=SimpleNamespace(
        comment_context={"post_id": "old-post", "page_id": "page-a"}, waba_msg_id="old-comment")))
    monkeypatch.setattr(conversation, "messaging_window", AsyncMock(return_value={"mode": "closed", "reason": "Window closed"}))
    public = AsyncMock()
    direct = AsyncMock()
    monkeypatch.setattr(meta_send, "reply_to_comment", public)
    monkeypatch.setattr(conversation, "send_to_channel", direct)
    with pytest.raises(RuntimeError, match="Window closed"):
        await conversation._deliver_agent_reply(None, SimpleNamespace(id="conv", channel="messenger", external_id="fake", wa_id=None), "Private customer details")
    public.assert_not_awaited()
    direct.assert_not_awaited()


@pytest.mark.asyncio
async def test_workspace_reads_only_the_selected_conversation_focus(monkeypatch):
    from app.routers.admin import get_active_product
    from app.services import active_product
    from app.core import permissions
    allowed = AsyncMock()
    monkeypatch.setattr(permissions, "require_permission", allowed)
    read = AsyncMock(return_value={"name": "Fictional Silver Tray", "source": "explicit_name", "price": 999,
                                   "customer_text": "Do not expose the raw text"})
    monkeypatch.setattr(active_product, "recall", read)
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(
        channel="messenger", external_id="current-contact", wa_id="different-linked-phone")))
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis="fictional-redis")))
    agent = object()
    result = await get_active_product("fictional-conversation", request, db, agent)
    allowed.assert_awaited_once_with(db, agent, "view_conversations", "Inbox access required")
    read.assert_awaited_once_with("fictional-redis", "messenger", "current-contact")
    assert result == {"focus": {"name": "Fictional Silver Tray", "source": "explicit_name"}}


@pytest.mark.asyncio
async def test_workspace_denies_access_before_reading_conversation(monkeypatch):
    from fastapi import HTTPException
    from app.core import permissions
    from app.routers.admin import get_active_product
    from app.services import active_product
    denied = AsyncMock(side_effect=HTTPException(status_code=403, detail="Inbox access required"))
    read = AsyncMock()
    monkeypatch.setattr(permissions, "require_permission", denied)
    monkeypatch.setattr(active_product, "recall", read)
    db = SimpleNamespace(get=AsyncMock())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis="fictional-redis")))
    with pytest.raises(HTTPException) as refused:
        await get_active_product("fictional-conversation", request, db, object())
    assert refused.value.status_code == 403
    db.get.assert_not_awaited()
    read.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure,status", [
    (None, None), ("permission", 403), ("owner", 409), ("inflight", 409),
    ("stale", 409), ("store", 503),
])
async def test_staff_clear_only_current_product_with_permission_owner_and_revision(monkeypatch, failure, status):
    import json
    from fastapi import HTTPException
    from app.core import permissions
    from app.models.conversation import InterceptMode
    from app.routers.admin import ActiveProductClearRequest, clear_active_product

    class Cache:
        def __init__(self):
            self.values = {"active-product:messenger:fictional-contact": json.dumps({
                "name": "Fictional Tray", "slug": "fixture-tray", "revision": "existing-revision",
            }), "waref:fixture": "historical order evidence", "active-product:whatsapp:fictional-contact": "other focus"}
            if failure == "inflight":
                self.values["agent:inflight:messenger:fictional-contact"] = "1"
        async def get(self, key):
            return self.values.get(key)
        async def set(self, key, value, *, ex):
            if failure == "store":
                raise RuntimeError("fictional Redis write failure")
            self.values[key] = value

    async def check_permission(db, agent, permission, detail):
        if failure == "permission" and permission == "reply_conversations":
            raise HTTPException(status_code=403, detail=detail)
    auth = AsyncMock(side_effect=check_permission)
    monkeypatch.setattr(permissions, "require_permission", auth)
    redis = Cache()
    original = dict(redis.values)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=redis)))
    agent = SimpleNamespace(id="staff-a")
    conv = SimpleNamespace(channel="messenger", external_id="fictional-contact", wa_id=None,
                           intercept_mode=InterceptMode.human, assigned_agent_id="other-staff" if failure == "owner" else agent.id)
    db = SimpleNamespace(get=AsyncMock(return_value=conv))
    body = ActiveProductClearRequest(expected_revision="stale-revision" if failure == "stale" else "existing-revision")
    if status:
        with pytest.raises(HTTPException) as refused:
            await clear_active_product("fictional-conv", body, request, db, agent)
        assert refused.value.status_code == status
        assert redis.values == original
    else:
        result = await clear_active_product("fictional-conv", body, request, db, agent)
        assert result["focus"]["operator_review"] is True and "name" not in result["focus"]
        assert [call.args[2] for call in auth.await_args_list] == ["view_conversations", "reply_conversations"]
        db.get.assert_awaited_once_with(Conversation, "fictional-conv", with_for_update=True)
        assert redis.values["waref:fixture"] == original["waref:fixture"]
        assert redis.values["active-product:whatsapp:fictional-contact"] == original["active-product:whatsapp:fictional-contact"]


@pytest.mark.skipif(not _sync_url() or not _reachable(_sync_url()), reason="requires isolated Postgres")
@pytest.mark.asyncio
async def test_receipt_scenarios_on_real_persisted_rows(fresh_db):  # noqa: F811
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    engine = create_async_engine(fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
                                 .replace("postgresql://", "postgresql+asyncpg://"))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    now = datetime.now(timezone.utc) - timedelta(minutes=1)
    future = datetime.now(timezone.utc) + timedelta(minutes=1)
    async with maker() as db:
        person = Person()
        db.add(person)
        await db.flush()
        conv = Conversation(channel="messenger", external_id="fictional-conversation", person_id=person.id)
        db.add(conv)
        await db.flush()
        def create(name, page, status, when=now, *, comment=False):
            row = Message(channel="messenger", external_id=conv.external_id,
                          conversation_id=conv.id, person_id=person.id, direction=MsgDirection.outbound,
                          sender=MsgSender.ai, text=name, waba_msg_id=name, created_at=when,
                          raw_meta=messaging.meta_delivery_metadata(page, name, {"delivery": {"status":status}}),
                          comment_context={"reply_to":"public-comment"} if comment else None)
            db.add(row)
            return row
        burst = [create(f"burst-{i}", "page-a", "sent") for i in range(25)]
        others = [create("other-page", "page-b", "sent"), create("unknown", "page-a", "unknown"),
                  create("failed", "page-a", "failed"), create("future", "page-a", "sent", future),
                  create("public", "page-a", "sent", comment=True), create("already-read", "page-a", "read")]
        await db.commit()
        watermark = int(datetime.now(timezone.utc).timestamp() * 1000)
        # All 25 accepted sends are covered, not just the newest twenty.
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "delivered", watermark, page_id="page-a") == 25
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "delivered", watermark, page_id="page-a") == 0
        for row in burst + others:
            await db.refresh(row)
        assert all(row.raw_meta["delivery"]["status"] == "delivered" for row in burst)
        assert [row.raw_meta["delivery"]["status"] for row in others] == ["sent", "unknown", "failed", "sent", "sent", "read"]
        # An exact matching provider receipt can confirm a known uncertain ID.
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "delivered", watermark,
                    page_id="page-a", message_ids=["unknown"]) == 1
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "read", watermark,
                    page_id="page-a", message_ids=["burst-0"]) == 1
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "delivered", watermark,
                    page_id="page-a", message_ids=["burst-0"]) == 0
        await db.refresh(burst[0])
        assert burst[0].raw_meta["delivery"]["status"] == "read"
        # Long Graph IDs remain useful for exact receipts even when the
        # historical WhatsApp quote-ID column cannot store the entire value.
        long_id = "mid." + "x" * 140
        await messaging.save_outbound_channel_message(db, None, "messenger", conv.external_id, "Long ID reply",
                                                     provider_reply_id={"message_id": long_id}, page_id="page-a")
        long_row = await db.scalar(select(Message).where(Message.raw_meta["provider_message_id"].astext == long_id))
        assert long_row.waba_msg_id is None and long_row.raw_meta["delivery"]["status"] == "sent"
        long_watermark = int((datetime.now(timezone.utc) + timedelta(seconds=1)).timestamp() * 1000)
        assert await messaging.record_meta_receipt(db, "messenger", conv.external_id, "read", long_watermark,
                    page_id="page-a", message_ids=[long_id]) == 1
        await db.refresh(long_row)
        assert long_row.raw_meta["provider_message_id"] == long_id
        assert long_row.raw_meta["delivery"]["status"] == "read"
    await engine.dispose()
