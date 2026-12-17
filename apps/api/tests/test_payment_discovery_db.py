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


def test_reconcile_without_history_page_or_matching_timestamp(env, world, monkeypatch):
    from app.models.message import Message
    from app.services.inbound_kinds import public_meta
    from app.routers import admin
    from app.models.agent import Agent
    from uuid import UUID
    from fastapi import HTTPException

    cache, hub = Cache(), {}
    client = httpx.AsyncClient

    def detail(request):
        assert request.method == "GET"
        oid = int(request.url.path.split("/")[-1])
        if oid == 42 and hub.get("down"):
            raise httpx.ReadTimeout("unavailable")
        data = order()
        data.update(id=oid, order_number=f"BH-{oid}")
        data["payments"][0]["order_id"] = oid
        if oid == 42:
            data.update(hub)
        return httpx.Response(200, json={"order": data})

    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(detail), **kw))

    async def run():
        async with env.maker() as db:
            person, other = Person(display_name="A"), Person(display_name="B")
            db.add_all([person, other])
            await db.flush()
            chat = Conversation(channel="messenger", external_id="mine", person_id=person.id)
            db.add_all([chat, Conversation(channel="messenger", external_id="other", person_id=other.id)])
            await db.flush()
            for oid in range(42, 53):
                db.add(OrderEvent(id=f"discovery-{oid}", wa_id="test", channel="messenger",
                                  person_id=other.id if oid == 52 else person.id,
                                  hub_order_id=oid, hub_order_number=f"BH-{oid}",
                                  hub_payment_status="pending" if oid == 42 else "paid"))

            def message(text, parent=None, outbound=False):
                m = Message(conversation_id=chat.id, channel=chat.channel, external_id=chat.external_id,
                            direction="outbound" if outbound else "inbound", reply_to_id=parent,
                            sender="ai" if outbound else "user", text=text,
                            created_at=datetime(2026, 12, 9, tzinfo=timezone.utc))
                db.add(m)
                return m
            parent = message("order update", outbound=True)
            parent.raw_meta = {"source": "hub_events", "reference": "BH-42"}
            await db.flush()
            matched = message("I paid for BH-42")
            message("I paid", parent.id)
            unlinked = message("I paid last night")
            unlinked.raw_meta = {"kind": "plain"}
            conflict = message("I paid for BH-43", parent.id)
            await db.commit()
            row = await db.get(OrderEvent, "discovery-42")
            staff = await db.get(Agent, UUID(world["ann"]))

            async def page():
                result = await review.payment_page(db, cache, None, True)
                assert result["before"] is not None
                return result["items"]
            for _ in range(2):
                rows = await page()
                paid = next(r for r in rows if r.get("order") == "BH-42")
                assert len(paid["reports"]) == 2
                assert {r["claim_id"] for r in rows if r.get("quote")} == {str(unlinked.id), str(conflict.id)}
                assert all(r.get("reference") is None for r in rows if r.get("quote"))
            assert not await review.link_claim(db, unlinked.id, 52, staff.id)
            assert not await review.link_claim(db, parent.id, 42, staff.id)

            auto_match, = await review._claims(db, matched.id)
            assert auto_match["reference"] == "BH-42" and not auto_match.get("linked_by_staff")
            assert auto_match["suggestions"] == [{"id": oid, "number": f"BH-{oid}"} for oid in range(51, 42, -1)]
            assert not await review.link_claim(db, matched.id, 52, staff.id)
            assert not await review.link_claim(db, matched.id, 43, staff.id, previous=42)
            assert await review.link_claim(db, matched.id, 43, staff.id)
            assert await review.link_claim(db, matched.id, None, staff.id, previous=43)
            assert (await review._claims(db, matched.id))[0]["reference"] == "BH-42"

            body = admin.PaymentLinkRequest(order_id=42)
            assert await admin.link_payment_report(unlinked.id, body, db, staff) == {"ok": True}
            assert await review.link_claim(db, unlinked.id, 42, staff.id)
            assert not await review.link_claim(db, unlinked.id, 43, staff.id)
            assert public_meta(unlinked.raw_meta) == {"kind": "plain"}
            paid = next(r for r in await page() if r.get("order") == "BH-42")
            assert len(paid["reports"]) == 3
            linked = next(r for r in paid["reports"] if r["claim_id"] == str(unlinked.id))
            assert linked["suggestions"] == [{"id": oid, "number": f"BH-{oid}"} for oid in range(51, 42, -1)]
            assert not await review.link_claim(db, unlinked.id, 52, staff.id, previous=42)
            replace = admin.PaymentLinkRequest(order_id=43, previous=42)
            assert await admin.link_payment_report(unlinked.id, replace, db, staff) == {"ok": True}
            paid = next(r for r in await page() if r.get("order") == "BH-43")
            relinked = next(r for r in paid["reports"] if r["claim_id"] == str(unlinked.id))
            assert relinked["linked_by_staff"] and relinked["reference"] == "BH-43"
            assert not await review.link_claim(db, unlinked.id, None, staff.id, previous=42)
            assert await review.link_claim(db, unlinked.id, None, staff.id, previous=43)
            assert unlinked.raw_meta == {"kind": "plain"}
            restored = next(r for r in await page() if r.get("claim_id") == str(unlinked.id))
            assert restored["reference"] is None and not restored.get("linked_by_staff")
            assert row.hub_payment_status == "pending"
            hub.update(fulfillment_status="shipped")
            await review.invalidate_order(cache, row)
            assert next(r for r in await page() if r.get("order") == "BH-42")["fulfillment"] == "Shipped"
            for state, change in [("unavailable", {"down": True}), ("refunded", {"payment_status": "refunded"}),
                                  ("cancelled", {"status": "cancelled"})]:
                hub.clear()
                hub.update(change)
                await review.invalidate_order(cache, row)
                rows = await page()
                assert not any(r.get("order") == "BH-42" for r in rows)
                assert [r["review_state"] for r in rows if r.get("reference") == "BH-42"] == [state, state]
            await db.execute(sa.text("""UPDATE agents SET custom_permissions='["view_orders","view_conversations"]'
                                        WHERE id=:id"""), {"id": staff.id})
            with pytest.raises(HTTPException) as exc:
                await admin.link_payment_report(unlinked.id, body, db, staff)
            assert exc.value.status_code == 403

    asyncio.run(run())


def test_two_staff_cannot_overwrite_same_report(env, world):
    from app.models.message import Message
    from uuid import UUID

    async def run():
        async with env.maker() as db:
            person = Person(display_name="Sample")
            db.add(person)
            await db.flush()
            chat = Conversation(channel="messenger", external_id="one-chat", person_id=person.id)
            db.add(chat)
            await db.flush()
            message = Message(conversation_id=chat.id, channel=chat.channel, external_id=chat.external_id,
                              direction="inbound", sender="user", text="I paid last night")
            db.add(message)
            for oid in [77, 78]:
                db.add(OrderEvent(id=f"discovery-{oid}", wa_id="test", channel=chat.channel,
                                  person_id=person.id, hub_order_id=oid, hub_order_number=f"BH-{oid}"))
            await db.commit()

        async def attempt(oid, staff):
            async with env.maker() as db:
                return await review.link_claim(db, message.id, oid, UUID(world[staff]))
        results = await asyncio.wait_for(asyncio.gather(attempt(77, "ann"), attempt(78, "ben")), 5)
        assert sorted(results) == [False, True]
        async with env.maker() as db:
            report, = await review._claims(db, message.id)
            assert report["hub_id"] == (77 if results[0] else 78)
            assert report["linked_by_staff"]

    asyncio.run(run())


def test_picker_cross_source_receipt_and_durable_pending_link(env, world, monkeypatch):
    from uuid import UUID
    from app.models.agent import Agent
    from app.models.message import Message
    from app.routers import admin
    from app.services.inbound_kinds import public_meta


    phone = "+254722333444"
    older = {**order(), "id": 42, "order_number": "BH-42", "customer_id": 7, "sales_bucket": "quoted",
             "invoice_document": {"number": "INV-42"},
             "receipt_documents": [{"number": "RCP-123", "payment_id": 81, "status": "issued"}]}
    older["payments"][0].update(id=81, payment_number="PAY-81",
                                 provider_transaction_id="TX-EXACT", status="pending")
    rows = [
        {"id": 47, "order_number": "WEB-47", "channel": "web"},
        {"id": 46, "order_number": "WA-46", "channel": "chat"},
        {"id": 45, "order_number": "POS-45", "channel": "till"},
        {"id": 44, "order_number": "BH-44", "channel": "quoted", "invoice_number": "INV-44"},
    ]
    unrelated = {**order(), "id": 90, "order_number": "BH-90", "customer_id": 8,
                 "customer_phone": "+256722333444"}
    unrelated["payments"][0].update(id=91, order_id=90, provider_transaction_id="TX-EXACT")
    flags = {"duplicate": False, "offline": False}

    def hub(request):
        route = request.url.path.split("/")[-1]
        assert request.method == "GET"
        if route == "by-phone":
            assert request.url.params["phone"] == phone
            return httpx.Response(200, json={"phone": phone, "customers": [{"id": 7}],
                                            "orders": rows, "orders_truncated": True})
        if route == "orders":
            assert request.url.params["search"] in {"INV-42", "TX-EXACT", "TX-EX", "RCP-123"}
            data = [older, unrelated] if flags["duplicate"] else [older]
            return httpx.Response(200, json={"data": data, "last_page": 1})
        assert request.url.params["include_receipt_documents"] == "1"
        if flags["offline"]:
            raise httpx.ReadTimeout("unavailable")
        return httpx.Response(200, json={"order": {"42": older, "90": unrelated}[route]})

    original = httpx.AsyncClient
    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    monkeypatch.setattr(review.settings, "hub_api_token", "synthetic")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(hub), **kw))

    async def run():
        async with env.maker() as db:
            chat = Conversation(channel="whatsapp", wa_id=phone[1:], external_id=phone[1:])
            db.add(chat)
            await db.flush()
            claim = Message(conversation_id=chat.id, channel="whatsapp", external_id=phone[1:],
                            direction="inbound", sender="user", text="I paid yesterday")
            db.add(claim)
            await db.commit()
            agent = await db.get(Agent, UUID(world["ann"]))

            async def lookup(**filters):
                return await admin.payment_transactions(claim.id, admin.PaymentLookupRequest(**filters), db, agent)

            history = await lookup()
            assert history["truncated"]
            assert [r["source"] for r in history["orders"]] == ["web", "whatsapp", "chat_till", "invoice"]
            assert (await lookup(reference="inv-42"))["orders"][0]["id"] == 42
            assert (await lookup(receipt="TX-EX"))["state"] == "receipt_unavailable"
            flags["duplicate"] = True
            result = await lookup(receipt="TX-EXACT")
            assert result["state"] == "receipt_conflict"
            assert 90 not in {r["id"] for r in result["orders"]}
            assert not any(r["selectable"] for r in result["orders"])
            flags["duplicate"] = False
            flags["offline"] = True
            assert (await lookup(receipt="TX-EXACT"))["state"] == "receipt_unavailable"
            flags["offline"] = False
            match = await lookup(receipt="tx-exact")
            assert match["state"] == "receipt_matched" and match["orders"][0]["id"] == 42
            assert set(match) == {"state", "orders", "truncated"}
            mismatch = await lookup(receipt="tx-exact", reference="INV-44")
            assert mismatch["state"] == "reference_conflict"
            assert not any(o["selectable"] for o in mismatch["orders"])
            printed = await lookup(receipt="rcp-123")
            assert printed["state"] == "receipt_matched" and printed["orders"][0]["id"] == 42
            older["receipt_documents"][0]["status"] = "void"
            assert (await lookup(receipt="RCP-123"))["state"] == "receipt_unavailable"
            older["receipt_documents"][0]["status"] = "issued"

            assert await review.link_claim(db, claim.id, 42, agent.id, from_picker=True, reference="INV-42")
            row, = (await review.payment_page(db, None, None, True))["items"]
            assert row["linked_by_staff"] and row["review_state"] == "receipt_needed" and row["hub_id"] == 42
            assert "TX-EXACT" not in str(row)
            assert await review.link_claim(db, claim.id, 42, agent.id, previous=42, from_picker=True,
                                           receipt="TX-EXACT", link_version=row["link_version"])
            assert not await review.link_claim(db, claim.id, 42, agent.id, previous=42, from_picker=True,
                                               receipt="TX-EXACT", link_version=row["link_version"])
            assert not public_meta((await db.get(Message, claim.id)).raw_meta)
            # The order has a separately approved full payment. The customer's
            # particular transaction is pending, so this report stays Pending.
            different = {**older["payments"][0], "id": 82, "payment_number": "PAY-82",
                         "provider_transaction_id": "TX-OTHER", "status": "paid"}
            older["payments"].append(different)
            row, = (await review.payment_page(db, None, None, True))["items"]
            assert row["review_state"] == "awaiting" and "order" not in row
            older["payments"][0]["status"] = "paid"
            del older["payments"][1]
            paid, = (await review.payment_page(db, None, None, True))["items"]
            assert paid["order"] == "BH-42" and paid["reports"][0]["claim_id"] == str(claim.id)
            older["payments"][0]["refunded_at"] = older["payments"][0]["approved_at"]
            row, = (await review.payment_page(db, None, None, True))["items"]
            assert row.get("order") is None

    asyncio.run(run())
