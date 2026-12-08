"""Read-only discovery. Real Postgres and simulated Redis time & Hub detail responses."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa

import app.main  # noqa: F401
from app.models.conversation import Conversation
from app.models.order_event import OrderEvent
from app.models.person import Person
from app.services import inbox_payments as review
from tests import test_calls_db as calls, test_security_db as security
from tests.test_inbox_payments import order

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = calls.pytestmark


@pytest.fixture(autouse=True)
def isolated_orders(fresh_db):
    # The shared throwaway fixture is module-scoped and the call fixture
    # clears conversations only. Each scenario needs an empty order mirror.
    assert fresh_db.rsplit("/", 1)[-1].startswith("sectest_")
    engine = sa.create_engine(fresh_db)
    try:
        with engine.begin() as connection:
            connection.execute(sa.delete(OrderEvent).where(OrderEvent.id.like("discovery-%")))
    finally:
        engine.dispose()


class Cache(calls.FakeRedis):
    async def mget(self, keys):
        return [self.store.get(k) for k in keys]

    def tick(self):
        self.store.pop(review._SCAN + ":lease", None)


def test_discovery_finds_missing_mirrors_and_requires_fresh_order_evidence(env, world, monkeypatch):
    hits, refunded = [], set()
    cache = Cache()
    client = httpx.AsyncClient

    def detail(request):
        oid = int(request.url.path.split("/")[-1])
        assert request.method == "GET"
        hits.append(oid)
        data = order()
        data.update(id=oid, order_number=f"BH-{oid}")
        data["payments"][0]["order_id"] = oid
        if oid > 3 and oid <= 217:
            data["payment_status"] = "pending"
        if oid in refunded:
            data["status"] = "refunded"
        return httpx.Response(200, json={"order": data})

    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(detail), **kw))

    async def run():
        async with env.maker() as db:
            # Replicate the count and status gap, without any real order or customer data.
            for oid in range(1, 231):
                person = Person(display_name=f"Test {oid}")
                db.add(person)
                await db.flush()
                db.add(Conversation(channel="messenger", external_id=f"chat-{oid}", person_id=person.id))
                db.add(OrderEvent(id=f"discovery-{oid}", wa_id="test", person_id=person.id, channel="messenger",
                                  hub_order_id=oid, hub_order_number=f"BH-{oid}",
                                  created_at=datetime.now(timezone.utc)-timedelta(days=90),
                                  hub_payment_status="paid" if oid > 217 else None))
            await db.commit()
            badge = await review.payment_page(db, cache, None, False)
            assert badge["incomplete"] and not hits and not cache.store
            await review._discover_batch(cache, env.maker)
            assert not hits
            first = await review.payment_page(db, cache, None, True)
            assert first["incomplete"] and len(first["items"]) == 8 and first["unchecked"] == 217
            hits.clear()
            for _ in range(28):
                cache.tick()
                count = len(hits)
                await asyncio.gather(review._discover_batch(cache, env.maker),
                                     review._discover_batch(cache, env.maker))
                assert len(hits) - count <= review.BATCH
            assert sorted(hits) == list(range(1, 218))
            first = await review.payment_page(db, cache, None, True)
            second = await review.payment_page(db, cache, first["before"], True)
            assert not first["incomplete"] and not second["incomplete"] and second["before"] is None
            assert first["unchecked"] is None
            assert len({r["person"] for r in first["items"] + second["items"]}) == 16
            assert (await db.get(OrderEvent, "discovery-1")).hub_payment_status is None
            assert not db.dirty and not db.new
            # Discovery only adds candidates. After the 60-second detail expires an
            # old cached hint must not make a refunded order appear as paid.
            refunded.add(1)
            await cache.delete("inbox:approval:v1:1:BH-1")
            page = await review.payment_page(db, cache, first["before"], True)
            assert hits[-1] == 1 and "BH-1" not in {r["order"] for r in page["items"]}
            assert len(page["items"]) == 7
            assert (await review.payment_page(db, None, None, True))["incomplete"]

    asyncio.run(run())


def test_discovery_timeout_restart_and_ambiguous_link(env, world, monkeypatch):
    cache = Cache()
    attempts = []

    async def check(client, redis, oid, number, verify):
        attempts.append(oid)
        if len(attempts) == 1:
            return None, True
        return {"amount": "220", "currency": "USD", "at": "2026-12-08T00:00:00+00:00"}, False

    monkeypatch.setattr(review, "_verify", check)

    async def run():
        async with env.maker() as db:
            person = Person(display_name="Example")
            db.add(person)
            await db.flush()
            db.add_all([Conversation(channel="messenger", external_id=name, person_id=person.id)
                        for name in ("left", "right")])
            db.add(OrderEvent(id="discovery-ambiguous", wa_id="test", person_id=person.id, channel="messenger",
                              hub_order_id=42, hub_order_number="BH-42", hub_payment_status="pending"))
            await db.commit()
            await review.payment_page(db, cache, None, True)
            await review._discover_batch(cache, env.maker)
            assert (await review.payment_page(db, cache, None, True))["incomplete"]
            cache.tick()
            await review._discover_batch(cache, env.maker)
            assert attempts == [42]
            cache.tick()
            await cache.delete(review._SCAN + ":order:42:BH-42")
            await review._discover_batch(cache, env.maker)
            page = await review.payment_page(db, cache, None, True)
            assert attempts == [42, 42] and page["incomplete"] and not page["items"]
            # A Redis restart loses hints, never the authoritative order or its linkage.
            cache.store.clear()
            assert (await review.payment_page(db, cache, None, True))["incomplete"]
            assert await cache.get(review._REQUESTED)

    asyncio.run(run())
