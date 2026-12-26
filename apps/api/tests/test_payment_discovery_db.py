"""Read-only discovery. Real Postgres and simulated Redis time & Hub detail responses."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import sqlalchemy as sa

import app.main  # noqa: F401
from app.models.conversation import Conversation
from app.models.checkout_attempt import CheckoutAttempt
from app.models.hub_event import HubEventRecord
from app.models.order_event import OrderEvent
from app.models.person import Person
from app.models.message import Message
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
            data["payments"] = []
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
            received = datetime(2026, 12, 8, tzinfo=timezone.utc)
            retry = received + timedelta(minutes=5)
            db.add_all([
                CheckoutAttempt(client_request_id="discovery-checkout", channel="messenger", store_key="mine",
                    person_id=person.id, fingerprint="fixture", state="placed", hub_order_id=42,
                    hub_order_number="BH-42", completed_at=received, buyer_phone="private fixture"),
                HubEventRecord(id="discovery-payment", type="order.paid", hub_order_id=42, order_number="BH-42",
                    received_at=received, next_attempt_at=retry, last_error="private fixture"),
                HubEventRecord(id="discovery-mismatch", type="order.paid", hub_order_id=42, order_number="BH-43",
                    received_at=retry, state="failed"),
            ])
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
                assert datetime.fromisoformat(paid["hub_checked_at"]).tzinfo is not None
                assert paid["order_progress"] == {
                    "checkout_recorded_at": received.isoformat(),
                    "payment_event_status": "retrying",
                    "payment_event_received_at": received.isoformat(),
                    "next_retry_at": retry.isoformat(),
                }
                assert {r["claim_id"] for r in rows if r.get("quote")} == {str(unlinked.id), str(conflict.id)}
                assert all(r.get("reference") is None for r in rows if r.get("quote"))
                assert all("order_progress" not in r for r in rows if r.get("quote"))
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
    from fastapi import HTTPException
    from types import SimpleNamespace
    from app.models.agent import Agent
    from app.models.message import Message
    from app.routers import admin
    from app.services.inbound_kinds import public_meta


    phone = "+254722333444"
    older = {**order(), "id": 142, "order_number": "BH-142", "customer_id": 7, "sales_bucket": "quoted",
             "invoice_document": {"number": "INV-142"},
             "receipt_documents": [{"number": "RCP-123", "payment_id": 81, "status": "issued"}]}
    older["payments"][0].update(id=81, order_id=142, payment_number="PAY-81",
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
    flags = {"duplicate": False, "offline": False, "denied": False, "phone_echo": "+2••••3444", "shared": False}

    def hub(request):
        route = request.url.path.split("/")[-1]
        if route == "receipt-lookup":
            import json
            payload = json.loads(request.content)
            assert request.method == "POST" and payload["phone"] == phone
            code = payload["receipt"]
            if flags["denied"]:
                return httpx.Response(403, json={"message": "Forbidden"})
            if flags["offline"]:
                raise httpx.ReadTimeout("unavailable")
            if flags["shared"]:
                state = "shared_phone"
            elif flags["duplicate"]:
                state = "receipt_conflict"
            elif code not in {"TX-EXACT", "RCP-123"} or (code == "RCP-123" and older["receipt_documents"][0]["status"] != "issued"):
                state = "receipt_unmatched"
            elif payload.get("expected_order_id") not in (None, 142):
                state = "reference_conflict"
            else:
                return httpx.Response(200, json={"status": "receipt_matched", "order_id": 142, "order_number": "BH-142", "payment_id": 81})
            return httpx.Response(200, json={"status": state})
        assert request.method == "GET"
        if route == "by-phone":
            assert request.url.params["phone"] == phone
            customers = [{"id": 7}, {"id": 8}] if flags["shared"] else [{"id": 7}]
            return httpx.Response(200, json={"phone": flags["phone_echo"], "customers": customers,
                                            "orders": rows, "orders_truncated": True})
        if route == "orders":
            assert request.url.params["search"] in {"INV-142", "TX-EXACT", "TX-EX", "RCP-123"}
            data = [older, unrelated] if flags["duplicate"] else [older]
            return httpx.Response(200, json={"data": data, "last_page": 1})
        assert request.url.params.get("include_receipt_documents") in (None, "1")
        if flags["offline"]:
            raise httpx.ReadTimeout("unavailable")
        return httpx.Response(200, json={"order": {"142": older, "90": unrelated}[route]})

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
            completed = datetime(2026, 1, 3, tzinfo=timezone.utc)
            db.add_all([
                claim,
                OrderEvent(id="discovery-picker-mirror", wa_id=phone[1:], channel="whatsapp",
                           hub_order_id=142, hub_order_number="BH-142", hub_payment_status="pending"),
                CheckoutAttempt(client_request_id="discovery-picker-checkout", channel="whatsapp",
                                store_key=phone[1:], fingerprint="fixture", state="placed",
                                hub_order_id=142, hub_order_number="BH-142", completed_at=completed),
            ])
            await db.commit()
            agent = await db.get(Agent, UUID(world["ann"]))

            async def lookup(**filters):
                return await admin.payment_transactions(claim.id, admin.PaymentLookupRequest(**filters), db, agent)

            flags["denied"] = True
            with pytest.raises(HTTPException) as forbidden:
                await lookup(receipt="TX-EXACT")
            assert forbidden.value.status_code == 403
            assert forbidden.value.detail == "hub_receipt_lookup_forbidden"
            flags["denied"] = False
            flags["shared"] = True
            assert await lookup(receipt="TX-EXACT") == {"state": "shared_phone", "orders": [], "truncated": False}
            flags["shared"] = False
            flags["phone_echo"] = "+2••••3445"
            with pytest.raises(HTTPException) as wrong_echo:
                await lookup()
            assert wrong_echo.value.status_code == 503
            flags["phone_echo"] = "+2••••3444"
            history = await lookup()
            assert history["truncated"]
            assert [r["source"] for r in history["orders"]] == ["web", "whatsapp", "chat_till", "invoice"]
            assert (await lookup(reference="inv-142"))["orders"][0]["id"] == 142
            assert (await lookup(receipt="TX-EX"))["state"] == "receipt_unmatched"
            flags["duplicate"] = True
            result = await lookup(receipt="TX-EXACT")
            assert result["state"] == "receipt_conflict"
            assert 90 not in {r["id"] for r in result["orders"]}
            assert not any(r["selectable"] for r in result["orders"])
            flags["duplicate"] = False
            flags["offline"] = True
            with pytest.raises(HTTPException) as offline:
                await lookup(receipt="TX-EXACT")
            assert offline.value.status_code == 503
            flags["offline"] = False
            match = await lookup(receipt="tx-exact")
            assert match["state"] == "receipt_matched" and match["orders"][0]["id"] == 142
            assert set(match) == {"state", "orders", "truncated"}
            assert match["orders"][0]["hub_transaction"]["status"] == "pending"
            assert (await lookup(receipt="tx-exact", reference="INV-14"))["state"] == "reference_conflict"
            mismatch = await lookup(receipt="tx-exact", reference="INV-44")
            assert mismatch["state"] == "reference_conflict"
            assert not any(o["selectable"] for o in mismatch["orders"])
            printed = await lookup(receipt="rcp-123")
            assert printed["state"] == "receipt_matched" and printed["orders"][0]["id"] == 142
            older["receipt_documents"][0]["status"] = "void"
            assert (await lookup(receipt="RCP-123"))["state"] == "receipt_unmatched"
            older["receipt_documents"][0]["status"] = "issued"

            assert await review.link_claim(db, claim.id, 142, agent.id, from_picker=True, reference="INV-142")
            row, = (await review.payment_page(db, None, None, True))["items"]
            assert row["linked_by_staff"] and row["review_state"] == "receipt_needed" and row["hub_id"] == 142
            assert "TX-EXACT" not in str(row)
            with pytest.raises(HTTPException) as no_receipt:
                await admin.link_payment_report(claim.id, admin.PaymentLinkRequest(
                    order_id=None, previous=142, from_picker=True, receipt="TX-EX",
                    link_version=row["link_version"]), db, agent)
            assert no_receipt.value.status_code == 409
            assert no_receipt.value.detail == "receipt_unmatched"
            assert await review.link_claim(db, claim.id, None, agent.id, previous=142, from_picker=True,
                                           receipt="TX-EXACT", link_version=row["link_version"])
            assert not await review.link_claim(db, claim.id, 142, agent.id, previous=142, from_picker=True,
                                               receipt="TX-EXACT", link_version=row["link_version"])
            assert not public_meta((await db.get(Message, claim.id)).raw_meta)
            # The order has a separately approved full payment. The customer's
            # particular transaction is pending, so this report stays Pending.
            different = {**older["payments"][0], "id": 82, "payment_number": "PAY-82",
                         "provider_transaction_id": "TX-OTHER", "status": "paid"}
            older["payments"].append(different)
            row, = (await review.payment_page(db, None, None, True))["items"]
            assert row["review_state"] == "awaiting" and "order" not in row
            assert row["hub_transaction"]["status"] == "pending"
            cached = Cache()
            awaiting, = (await review.payment_page(db, cached, None, True))["items"]
            assert awaiting["review_state"] == "awaiting"
            older["payments"][0]["status"] = "paid"
            del older["payments"][1]
            assert await review.link_claim(db, claim.id, None, agent.id, previous=142, from_picker=True,
                                           receipt="RCP-123", link_version=awaiting["link_version"])
            paid, = (await review.payment_page(db, cached, None, True))["items"]
            assert paid["order"] == "BH-142" and paid["reports"][0]["claim_id"] == str(claim.id)
            assert datetime.fromisoformat(paid["hub_checked_at"]).tzinfo is not None
            assert paid["order_progress"] == {"checkout_recorded_at": completed.isoformat()}
            assert paid["hub_transaction"] == {"status": "paid", "approval": "approved"}
            # The general order-event cache and the receipt cache can both
            # contain old Paid evidence when an order is later refunded.
            mirror_event = await db.get(OrderEvent, "discovery-picker-mirror")
            mirror_event.hub_payment_status = "paid"
            await db.commit()
            fresh = (await review.payment_page(db, cached, None, True))["items"]
            assert sum(row.get("order") == "BH-142" for row in fresh) == 1
            assert await cached.get("inbox:approval:v1:142:BH-142")
            older["status"] = "refunded"
            older["payments"][0]["refunded_at"] = older["payments"][0]["approved_at"]
            passive = await review.payment_page(db, cached, None, False)
            assert not any(row.get("order") == "BH-142" for row in passive["items"])
            flags["offline"] = True
            unavailable = await review.payment_page(db, cached, None, True)
            assert unavailable["incomplete"]
            assert not any(row.get("order") == "BH-142" for row in unavailable["items"])
            flags["offline"] = False
            refunded = await review.payment_page(db, cached, None, True)
            assert not any(row.get("order") == "BH-142" for row in refunded["items"])
            older["status"] = "confirmed"
            older["payments"][0]["refunded_at"] = None
            restored = (await review.payment_page(db, cached, None, True))["items"]
            assert sum(row.get("order") == "BH-142" for row in restored) == 1
            mirror_event.hub_payment_status = "pending"
            await db.commit()
            older["payment_status"] = "partial"
            older["payments"][0]["counted_amount"] = "20.00"
            mirror = SimpleNamespace(hub_order_id=142, hub_order_number="BH-142")
            await review.invalidate_order(cached, mirror)
            partial, = (await review.payment_page(db, cached, None, True))["items"]
            assert partial["review_state"] == "partial" and partial["balance"]
            assert "order" not in partial
            older["payment_status"] = "paid"
            older["payments"][0]["counted_amount"] = older["total_amount"]
            older["payments"][0]["refunded_at"] = older["payments"][0]["approved_at"]
            await review.invalidate_order(cached, mirror)
            row, = (await review.payment_page(db, cached, None, True))["items"]
            assert row.get("order") is None
            assert row["hub_transaction"]["status"] == "refunded"

    asyncio.run(run())


def test_numbered_till_claim_uses_the_verified_phone_and_enters_paid(env, world, monkeypatch):
    from app.agent import review as reply_review, tools
    from app.models.message import Message
    from tests.test_security_db import _as

    phone, other_phone = "+254722333444", "+256722333444"
    reference = "POS-260103-ABCDE"
    receipt = f"I paid KES 1,200 by M-Pesa for order {reference}. Please confirm it."
    whatsapp = order()
    whatsapp.update(order_number="WA-260101-ABCDE", total_amount="1000.00", currency_code="KES")
    whatsapp["payments"][0]["counted_amount"] = "1000.00"
    till = order()
    till.update(id=43, order_number=reference, customer_id=7, customer_phone=phone,
                total_amount="1200.00", currency_code="KES", status="completed")
    till["payments"][0].update(order_id=43, counted_amount="1200.00", payment_method="mpesa_manual")
    requests = []

    def hub(request):
        requests.append(request.url.path)
        assert request.method == "GET" and request.url.host == "hub.invalid"
        part = request.url.path.split("/")[-1]
        if part == "by-phone":
            # Even a contradictory detail returned through a phone lookup
            # must never confirm someone else's sale.
            requested = request.url.params["phone"]
            return httpx.Response(200, json={"phone": requested, "customers": [{"id": 7}],
                                            "orders": [till, whatsapp], "orders_truncated": False})
        return httpx.Response(200, json={"order": {"42": whatsapp, "43": till}[part]})

    client = httpx.AsyncClient
    monkeypatch.setattr(review.settings, "hub_api_url", "https://hub.invalid")
    monkeypatch.setattr(review.settings, "hub_api_token", "fixture")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(hub), **kw))
    cache = Cache()
    env.client.app.state.redis = cache

    async def seed():
        async with env.maker() as db:
            conversation = Conversation(channel="whatsapp", wa_id=phone[1:], external_id=phone[1:])
            db.add(conversation)
            await db.flush()
            claim = Message(conversation_id=conversation.id, channel="whatsapp", external_id=phone[1:],
                            direction="inbound", sender="user", text=receipt)
            db.add_all([claim, OrderEvent(id="discovery-older-whatsapp", wa_id=phone[1:], channel="whatsapp",
                                          hub_order_id=42, hub_order_number=whatsapp["order_number"],
                                          hub_payment_status="paid")])
            await db.commit()
            return str(claim.id)

    async def check_agent():
        async with env.maker() as db:
            ctx = tools.ToolContext(db=db, redis=cache, wa_id=phone[1:], customer_words=(receipt,))
            checked = await tools.run_tool("check_order_status", {}, ctx)
            assert checked["order_number"] == reference and checked["total_amount"] == "1200.00"
            assert checked["payment_verified"] and checked["status"] == "completed"
            assert requests[-2:] == ["/api/v1/admin/orders/by-phone", "/api/v1/admin/orders/43"]
            count = len(requests)
            ctx.public_comment = True
            public = await tools.run_tool("check_order_status", {}, ctx)
            assert not public["found"] and len(requests) == count
            ctx.public_comment = False
            ctx.wa_id = other_phone[1:]
            wrong_phone = await tools.run_tool("check_order_status", {}, ctx)
            assert not wrong_phone["found"] and "total_amount" not in wrong_phone
            ctx.wa_id = phone[1:]
            ctx.customer_words = ("I paid order POS-260103-UNKNOWN",)
            unknown = await tools.run_tool("check_order_status", {}, ctx)
            assert not unknown["found"] and "order_number" not in unknown
            ctx.customer_words = (receipt + f" Or {whatsapp['order_number']}?",)
            count = len(requests)
            unclear = await tools.run_tool("check_order_status", {"order_number": reference}, ctx)
            assert not unclear["found"] and len(requests) == count
            ctx.customer_words = (receipt,)
            till["payments"][0]["approval_status"] = "pending_review"
            unverified = await tools.run_tool("check_order_status", {}, ctx)
            assert unverified["payment_status"] == "verification_needed"
            assert reply_review.paid_ack_without_source(
                "Thank you for your payment.", [{"tool": "check_order_status", "out": unverified}],
            )

    claim_id = asyncio.run(seed())
    headers = _as(world["boss"])
    path = "/api/admin/conversations/payment-review"
    response = env.client.get(path, params={"verify": "true"}, headers=headers)
    assert response.status_code == 200, response.text
    paid = next(row for row in response.json()["items"] if row.get("order") == reference)
    assert paid["amount"] == "1200.00" and paid["currency"] == "KES" and paid["fulfillment"] == "Completed"
    assert paid["reports"][0]["claim_id"] == claim_id
    assert datetime.fromisoformat(paid["hub_checked_at"]).tzinfo is not None
    count = len(requests)
    cached = env.client.get(path, params={"verify": "false"}, headers=headers)
    # Passive views do not reuse positive approval evidence that may have
    # been invalidated by a refund, and must not issue background Hub reads.
    assert not any(row.get("order") == reference for row in cached.json()["items"])
    assert len(requests) == count

    # An exact order reference cached before a refund cannot manufacture Paid.
    till["status"] = "refunded"
    refunded = env.client.get(path, params={"verify": "true"}, headers=headers)
    assert refunded.status_code == 200
    assert not any(row.get("order") == reference for row in refunded.json()["items"])
    till["status"] = "completed"
    restored = env.client.get(path, params={"verify": "true"}, headers=headers)
    assert sum(row.get("order") == reference for row in restored.json()["items"]) == 1

    asyncio.run(check_agent())
    pending = env.client.get(path, params={"verify": "true"}, headers=headers).json()["items"]
    assert not any(row.get("order") == reference for row in pending)
    assert any(row.get("claim_id") == claim_id for row in pending)


def test_hub_discovery_rechecks_old_negatives_and_surfaces_confirm_without_duplicate_claim(env, world, monkeypatch):
    cache = Cache()
    now = datetime.now(timezone.utc)
    # Four order types and a real order whose older mirror incorrectly says paid.
    automatic = dict(id=31, order_number="BH-31", total_amount="220.00", currency_code="USD",
                     payment_status="paid", status="processing",
                     payments=[dict(id=310, order_id=31, status="paid", counted_amount="220.00",
                                    requires_approval=False, approval_status=None, paid_at=now.isoformat())])
    awaiting = dict(id=32, order_number="BH-32", total_amount="220.00", currency_code="USD",
                    payment_status="pending_approval", status="pending",
                    payments=[dict(id=320, order_id=32, status="pending", requires_approval=True,
                                   approval_status="pending_review")])
    partial = dict(id=33, order_number="BH-33", total_amount="220.00", currency_code="USD",
                   payment_status="partial", status="processing",
                   payments=[dict(id=330, order_id=33, status="paid", requires_approval=False,
                                  approval_status=None, counted_amount="50.00", paid_at=now.isoformat())])
    unpaid = dict(id=34, order_number="BH-34", total_amount="220.00", currency_code="USD",
                  payment_status="pending", status="pending", payments=[])
    contradicted = dict(id=35, order_number="BH-35", total_amount="220.00", currency_code="USD",
                       payment_status="paid", status="processing", payments=[])
    hub = {row["id"]: row for row in (automatic, awaiting, partial, unpaid, contradicted)}
    hits = []

    async def check(client, redis, oid, number, verify):
        if not verify:
            return None, True
        hits.append(oid)
        return review._checked_review_detail(hub[oid], oid, number), False

    monkeypatch.setattr(review, "_verify", check)

    async def run():
        async with env.maker() as db:
            for oid in hub:
                person = Person(display_name=f"Fictional {oid}")
                db.add(person)
                await db.flush()
                chat = Conversation(channel="messenger", external_id=f"hub-clearing-{oid}", person_id=person.id)
                db.add(chat)
                await db.flush()
                db.add(OrderEvent(id=f"discovery-hub-clearing-{oid}", wa_id="test",
                                  person_id=person.id, channel="messenger", hub_order_id=oid,
                                  hub_order_number=f"BH-{oid}", hub_payment_status="paid" if oid==35 else "pending"))
                if oid==32:
                    db.add(Message(conversation_id=chat.id, channel=chat.channel, external_id=chat.external_id,
                                   direction="inbound", sender="user", text="I have paid for BH-32.", created_at=now))
            await db.commit()
            for oid in (31,32,33,34):
                await cache.set(f"{review._SCAN}:order:{oid}:BH-{oid}", "negative")
            initial = await review.payment_page(db, cache, None, True)
            assert initial["incomplete"] and initial["unchecked"] == 4
            await review._discover_batch(cache, env.maker)
            page = await review.payment_page(db, cache, None, True)
            assert not page["incomplete"] and page["unchecked"] is None
            assert page["before"] is None
            rows = page["items"]
            paid_rows = [r for r in rows if r.get("order")]
            assert [r["hub_id"] for r in paid_rows] == [31]
            confirm = [r for r in rows if r.get("review_state") in ("awaiting","partial")]
            assert sorted(r["hub_id"] for r in confirm) == [32,33,35]
            assert len([r for r in confirm if r.get("claim_id")]) == 1
            assert next(r for r in confirm if r["hub_id"]==33)["balance"] == "170.00"
            assert all(r.get("hub_payment_pending") for r in confirm)
            assert not any(r["hub_id"]==34 for r in rows)
            assert await cache.get(f"{review._SCAN}:order:31:BH-31") == "candidate"
            assert await cache.get(f"{review._SCAN}:order:33:BH-33") == "confirm"
            assert await cache.get(f"{review._SCAN}:order:34:BH-34") == "checked_v2"
            # A future Hub cancellation drops the approval work; a hint cannot
            # resurrect it without fresh evidence.
            hub[33]["status"] = "cancelled"
            rows = (await review.payment_page(db, cache, None, True))["items"]
            assert not any(r.get("hub_id")==33 for r in rows)
            assert (await db.get(OrderEvent,"discovery-hub-clearing-31")).hub_payment_status == "pending"
            assert not db.dirty and not db.new
    asyncio.run(run())
