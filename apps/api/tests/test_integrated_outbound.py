"""Fictional end-to-end boundaries for the integrated conversation change."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.main  # noqa: F401
from app.agent import runtime
from app.services import request_coverage


def test_partial_media_retains_missing_product_details(monkeypatch):
    monkeypatch.setattr(runtime, "_still_ai", AsyncMock(return_value=True))
    first = {"ok": True, "sent_cards": 1, "delivery": "sent",
             "products": [{"name": "Silver Tray", "price": "USD 180", "link": "https://example.test/tray"}]}
    second = {"ok": True, "sent_cards": 1, "delivery": "unknown"}
    ctx = SimpleNamespace(outbox=[
        {"kind": "cards", "key": ("gold", "silver"), "send": AsyncMock(return_value=first)},
        {"kind": "cards", "key": ("cups",), "send": AsyncMock(return_value=second)},
    ])
    log = [{"tool": "send_product_cards", "out": {"queued": True, "queue_key": ["gold", "silver"]}},
           {"tool": "send_product_cards", "out": {"queued": True, "queue_key": ["cups"]}}]
    reply = asyncio.run(runtime._flush_outbox(ctx, "Here are the photos. Thank you.",
                                             held=False, redis=None, channel="messenger",
                                             key="fictional", check_ownership=True, tool_log=log))
    assert "Silver Tray — USD 180" in reply
    assert "confirm whether the photos went through" in reply
    assert "Here are the photos" not in reply
    assert log[0]["out"]["delivery"] == "sent"
    assert log[1]["out"]["delivery"] == "unknown"
    assert log[1]["out"]["ok"] is False


def test_media_stops_when_human_takes_ownership(monkeypatch):
    monkeypatch.setattr(runtime, "_still_ai", AsyncMock(side_effect=[True, False]))
    send_first, send_second = AsyncMock(return_value={"sent_cards": 1}), AsyncMock()
    ctx = SimpleNamespace(outbox=[
        {"kind": "cards", "key": ("a",), "send": send_first},
        {"kind": "cards", "key": ("b",), "send": send_second},
    ])
    asyncio.run(runtime._flush_outbox(ctx, "Thank you.", held=False, redis=None,
                                     channel="whatsapp", key="fictional", check_ownership=True))
    assert send_first.await_count == 1
    assert send_second.await_count == 0
    assert ctx.outbox_ownership_lost


class FakeRedis:
    def __init__(self):
        self.hashes = {}

    async def hgetall(self, key):
        return dict(self.hashes.get(key, {}))

    async def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    async def hdel(self, key, field):
        self.hashes.get(key, {}).pop(field, None)

    async def expire(self, key, ttl):
        pass


def test_unanswered_request_keeps_its_variant_and_channel():
    async def scenario():
        redis = FakeRedis()
        silver = {"product_id": 1, "variant_id": 2}
        gold = {"product_id": 1, "variant_id": 3}
        await request_coverage.record_delivered(redis, "whatsapp", "fake", "How much is the silver tray?",
                                                "It is available.", subject=silver, inbound_ids=["in-1"])
        records = await request_coverage.pending(redis, "whatsapp", "fake")
        assert [i["kind"] for i in records.values()] == ["price"]
        assert not request_coverage.relevant(records, gold, "How much is the gold tray?")
        await request_coverage.record_delivered(redis, "whatsapp", "fake", "How much is the gold tray?",
                                                "USD 220.", subject=gold, inbound_ids=["in-2"])
        assert await request_coverage.pending(redis, "whatsapp", "fake") == records
        assert not await request_coverage.pending(redis, "messenger", "fake")
        await request_coverage.record_delivered(redis, "whatsapp", "fake", "How much is the silver tray?",
                                                "USD 180.", subject=silver, inbound_ids=["in-3"])
        assert not await request_coverage.pending(redis, "whatsapp", "fake")

    asyncio.run(scenario())


def test_rejected_personalization_does_not_consume_one_time_reservation(monkeypatch):
    from app import database
    from app.services import name_confirmation, new_year_greeting

    person = SimpleNamespace(id="fictional", display_name="Spirit", state={})
    db = AsyncMock()
    db.scalar.return_value = person
    session = AsyncMock()
    session.__aenter__.return_value = db
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(new_year_greeting, "active", lambda: True)
    monkeypatch.setattr(new_year_greeting, "_already_reserved", AsyncMock(return_value=False))
    seasonal_reserve = AsyncMock(return_value=True)
    monkeypatch.setattr(new_year_greeting, "_reserve", seasonal_reserve)
    monkeypatch.setattr(name_confirmation.once_per_person, "already_reserved", AsyncMock(return_value=False))
    name_reserve = AsyncMock(return_value=True)
    monkeypatch.setattr(name_confirmation.once_per_person, "reserve", name_reserve)
    body = "Thank you. We can help."
    facts = {"reply_language": "en", "seasonal_greeting": True, "name_confirmation": True}

    async def scenario():
        for decorator in (new_year_greeting.decorate, name_confirmation.decorate):
            result = await decorator("whatsapp", "fictional", "Hello", body, facts, validate=lambda candidate: False)
            assert result == body
        assert seasonal_reserve.await_count == name_reserve.await_count == 0
        assert db.commit.await_count == 0

    asyncio.run(scenario())
