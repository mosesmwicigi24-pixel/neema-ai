"""Run the staff filters and payment evidence queries on real PostgreSQL."""
import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

import app.main  # noqa: F401
from app.models.agent import Agent
from app.models.agent_action import AgentAction
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.models.person import Person
from app.routers import admin
from app.services import inbox_payments, timeline
from tests import test_calls_db as calls, test_security_db as security

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = calls.pytestmark


def test_staff_inbox_lists_and_confirmation(env, world, monkeypatch):
    async def run():
        now = datetime.now(timezone.utc)
        async with env.maker() as db:
            staff = await db.get(Agent, UUID(world["ann"]))
            person = Person(display_name="Example")
            db.add(person)
            await db.flush()
            mine = Conversation(channel="messenger", external_id="chat-a", person_id=person.id,
                                intercept_mode="human", assigned_agent_id=staff.id)
            theirs = Conversation(channel="facebook", external_id="chat-b", person_id=person.id,
                                  intercept_mode="human", assigned_agent_id=UUID(world["ben"]))
            db.add_all([mine, theirs])
            await db.flush()
            db.add_all([Message(conversation_id=mine.id, direction="inbound", sender="user",
                                channel=mine.channel, external_id=mine.external_id, text="I paid for BH-42",
                                created_at=now - timedelta(seconds=15)),
                        AgentAction(conversation_id=theirs.id, due_at=now - timedelta(hours=1)),
                        AgentAction(conversation_id=mine.id, due_at=now + timedelta(hours=1)),
                        AgentAction(conversation_id=mine.id, status="sent", due_at=now - timedelta(days=1)),
                        OrderEvent(id="synthetic", wa_id="test", person_id=person.id, channel=mine.channel,
                                   hub_order_id=42, hub_order_number="BH-42", hub_payment_status="paid")])
            await db.commit()
            await timeline.note(db, channel=mine.channel, contact=mine.external_id, kind="customer_state",
                                summary="Says they have paid", args={"said": "paid_claim"})
            summary = await admin.conversations_summary(db, staff)
            assert [summary[k] for k in ("total", "needs", "due")] == [1, 1, 1]
            assert summary["owners"] == {"human": 1, "yours": 1, "team": 1}
            assert summary["human"] == 2
            assert summary["attention"] == 1
            combined = await admin.list_conversations(limit=1, db=db, agent=staff, queue="attention")
            assert {r["id"] for r in combined["items"]} == {str(mine.id), str(theirs.id)}
            assert combined["next_cursor"] is None
            for where, ids in [({"queue": "needs"}, [mine.id]), ({"queue": "due"}, [theirs.id]),
                               ({"owner": "team"}, [theirs.id]), ({"owner": "yours", "tab": "read"}, []),
                               ({"queue": "due", "channel": "messenger"}, [])]:
                page = await admin.list_conversations(limit=10, db=db, agent=staff, **where)
                assert [r["id"] for r in page["items"]] == [str(i) for i in ids]
                for row in page["items"]:
                    assert row["follow_up_due"] == (row["id"] == str(theirs.id))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
            result = await admin.inbox_payment_review(request, db=db, agent=staff)
            assert result["incomplete"] and len(result["items"]) == 1
            assert result["items"][0]["quote"] == "I paid for BH-42"

            assert result["items"][0]["reference"] == "BH-42"

            async def checked(client, redis, oid, number, verify):
                assert verify and (oid, number) == (42, "BH-42")
                return {"at": now.isoformat(), "amount": "220.00", "currency": "USD"}, False

            monkeypatch.setattr(inbox_payments, "_verify", checked)
            page = await admin.inbox_payment_review(request, db=db, agent=staff, verify=True)
            assert not page["incomplete"] and page["items"][-1]["order"] == "BH-42"
            assert all(r["conversation_id"] == str(mine.id) and "wa_id" not in r for r in page["items"])

    asyncio.run(run())


def test_glance_requires_existing_contact_and_verified_hub_history(env, world, monkeypatch):
    from app.routers import crm
    from app.services import purchase_history
    from app.services.channel import get_or_create_conversation
    from app.services.messaging import provision_user

    async def read(*args):
        return {"status": "ok", "orders": [
            {"kind": "paid", "currency_code": "USD", "total": 220, "payment_status": "paid", "id": 99},
            {"kind": "paid", "currency_code": "KES", "total": 18000, "payment_status": "paid", "id": 101},
        ]}

    async def empty(*args):
        return {"status": "none", "orders": []}

    async def verified(*args, **kwargs):
        return [handle], []

    async def offline(*args, **kwargs):
        raise TimeoutError

    handle = "254711000001"
    monkeypatch.setattr(purchase_history, "read", read)
    monkeypatch.setattr(purchase_history, "verified_phones", verified)

    async def run():
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
        async with env.maker() as db:
            staff = await db.get(Agent, UUID(world["ann"]))
            user = await provision_user(db, handle, name="Example")
            chat = await get_or_create_conversation(db, "whatsapp", handle, wa_id=handle)
            chat.person_id = user.person_id
            await db.commit()
            facts = await crm.conversation_glance(chat.id, request, db, staff)
            assert set(facts) == {"lead_score", "collected"}
            assert facts["collected"] == [{"currency": "KES", "orders": 1, "amount": 18000},
                                           {"currency": "USD", "orders": 1, "amount": 220}]
            purchases = await crm.conversation_glance(chat.id, request, db, staff, purchases=True)
            assert {order["hub_id"] for order in purchases["purchases"]} == {99, 101}
            assert not db.new and not db.dirty
            monkeypatch.setattr(purchase_history, "read", empty)
            assert (await crm.conversation_glance(chat.id, request, db, staff, purchases=True))["purchases"] == []
            monkeypatch.setattr(purchase_history, "verified_phones", offline)
            assert (await crm.conversation_glance(chat.id, request, db, staff, purchases=True))["purchases"] is None
            assert (await crm.conversation_glance(chat.id, request, db, staff))["collected"] == []

    asyncio.run(run())


def test_attention_unread_and_waiting_are_distinct(env, world):
    async def run():
        now = datetime.now(timezone.utc)
        async with env.maker() as db:
            staff = await db.get(Agent, UUID(world["ann"]))
            other = UUID(world["ben"])
            rows = [Conversation(channel="messenger", external_id=f"action-{i}",
                                 intercept_mode=mode, assigned_agent_id=who)
                    for i, (mode, who) in enumerate([
                        ("human", None), ("human", staff.id), ("human", other),
                        ("paused", staff.id), ("ai", None), ("human", None), ("ai", None)])]
            db.add_all(rows)
            await db.flush()
            ids = [str(r.id) for r in rows]
            for r in rows[:5]:
                db.add(Message(conversation_id=r.id, direction="inbound", sender="user",
                               channel=r.channel, external_id=r.external_id, text="Hello", created_at=now))
            for i, status in [(1, "planned"), (1, "needs_approval"), (6, "needs_approval"), (5, "sent")]:
                db.add(AgentAction(conversation_id=rows[i].id, status=status, due_at=now - timedelta(hours=1)))
            await db.commit()

            async def listed(**filters):
                result = []
                cursor = None
                while True:
                    page = await admin.list_conversations(db=db, agent=staff, limit=1, cursor=cursor, **filters)
                    result.extend(r["id"] for r in page["items"])
                    cursor = page["next_cursor"]
                    if not cursor:
                        assert len(result) == len(set(result))
                        return set(result)

            counts = await admin.conversations_summary(db, staff)
            assert counts["attention"] == 3 and counts["needs"] == 2 and counts["due"] == 2
            assert counts["owners"]["yours"] == 2
            assert await listed(owner="yours") == {ids[1], ids[3]}
            assert await listed(queue="needs") == {ids[0], ids[1]}
            assert await listed(queue="attention") == {ids[0], ids[1], ids[6]}
            assert await listed(tab="unread") == set(ids[:4])
            assert await listed(owner="waiting") == {ids[0], ids[5]}
            assert await listed(owner="waiting", queue="attention") == {ids[0]}
            assert await listed(owner="team", queue="attention") == set()
            assert await listed(queue="attention", mode="ai") == {ids[6]}
            assert await listed(queue="attention", channel="facebook") == set()
            # Reading a reply clears that reason only. A due task still needs attention.
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
            for r in rows[:2]:
                assert (await admin.mark_conversation_read(r.id, request, db, staff))["was_unread"]
            assert await listed(queue="attention") == {ids[1], ids[6]}
            assert await listed(queue="needs") == set()
            counts = await admin.conversations_summary(db, staff)
            assert counts["attention"] == 2 and counts["needs"] == 0
            from app.services.conversation import release_conversation
            await release_conversation(db, ids[3], staff)
            assert await listed(owner="yours") == {ids[1]}
            assert ids[3] in await listed()

    asyncio.run(run())


def test_order_visibility_and_returning_buyers(env, world):
    import pytest
    from fastapi import HTTPException
    from sqlalchemy import text

    async def run():
        async with env.maker() as db:
            allowed = await db.get(Agent, UUID(world["ann"]))
            limited = await db.get(Agent, UUID(world["ben"]))
            await db.execute(text("""UPDATE agents SET custom_permissions='["view_conversations"]'
                                     WHERE id=:id"""), {"id": limited.id})
            chats = []
            for i, (status, payment) in enumerate([("processing", "paid"), ("cancelled", "paid"),
                                                    ("open", "pending"), ("refunded", "paid"),
                                                    ("pending", "partial"), ("delivered", "settled")]):
                person = Person(display_name="Same")
                db.add(person)
                await db.flush()
                chat = Conversation(channel="messenger", external_id=f"buyer-{i}", person_id=person.id)
                db.add(chat)
                chats.append(chat)
                db.add(OrderEvent(id=f"reg-{i}", wa_id=f"w-{i}", person_id=person.id, subtotal=4321,
                                  hub_order_id=710+i, hub_status=status, hub_payment_status=payment))
            await db.flush()
            first = chats[0]
            db.add(Message(conversation_id=first.id, direction="inbound", sender="user",
                           channel=first.channel, external_id=first.external_id, text="Hi"))
            await db.commit()
            await timeline.note(db, channel=first.channel, contact=first.external_id, kind="customer_state",
                                summary="Paid USD 4321", detail="4321")
            full = await admin.get_conversation_activity(str(first.id), db, allowed)
            assert full["orders_visible"] and any(e["kind"] == "order" for e in full["events"])
            safe = await admin.get_conversation_activity(str(first.id), db, limited)
            assert not safe["orders_visible"]
            for event in safe["events"]:
                public_content = {key: value for key, value in event.items() if key not in {"id", "at"}}
                assert "4321" not in str(public_content)
            assert not any(e["kind"] == "order" for e in safe["events"])
            assert (await admin.conversations_summary(db, limited))["returning"] is None
            assert (await admin.conversations_summary(db, allowed))["returning"] == 2
            result = await admin.list_conversations(tab="returning", limit=10, db=db, agent=allowed)
            assert {r["id"] for r in result["items"]} == {str(first.id), str(chats[-1].id)}
            for call in [admin.list_orders(db=db, agent=limited), admin.get_order("reg-0", db, limited),
                         admin.list_conversations(tab="returning", limit=10, db=db, agent=limited)]:
                with pytest.raises(HTTPException) as exc:
                    await call
                assert exc.value.status_code == 403
            await db.execute(text("""UPDATE agents SET custom_permissions='["view_orders"]'
                                     WHERE id=:id"""), {"id": limited.id})
            with pytest.raises(HTTPException) as exc:
                await admin.get_conversation_activity(str(first.id), db, limited)
            assert exc.value.status_code == 403

    asyncio.run(run())


def test_repeat_work_checks_exact_hub_history_and_drops_only_handled_chats(env, world, monkeypatch):
    import pytest
    from fastapi import HTTPException
    from sqlalchemy import text as sql
    from app.models.person import Identifier
    from app.services import purchase_history
    from app.services.conversation import release_conversation

    def order(oid, customer=41, payment="paid"):
        return {"id": oid, "order_number": f"POS-{oid}", "customer_id": customer,
                "payment_status": payment, "status": "completed", "total_amount": "1000", "currency_code": "KES"}

    good = "254711000101"
    shared = "254711000102"
    one = "254711000103"
    offline = "254711000104"
    weak = "254711000105"
    asked = set()

    async def ask(phone):
        asked.add(phone)
        if phone == offline:
            return purchase_history.UNAVAILABLE, None, "timeout"
        customers = [{"id": 41}, {"id": 42}] if phone == shared else [{"id": 41}]
        orders = [order(701), order(701), order(702, payment="partially_paid"), order(703, customer=99)]
        if phone != one:
            orders.append(order(704))
        return purchase_history.OK, {"phone": f"+{phone[0]}••••{phone[-4:]}", "customers": customers,
                                     "orders": orders, "orders_truncated": False}, ""

    monkeypatch.setattr("app.services.payment_picker._ask", ask)

    async def run():
        now = datetime.now(timezone.utc)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
        async with env.maker() as db:
            staff = await db.get(Agent, UUID(world["ann"]))
            limited = await db.get(Agent, UUID(world["ben"]))
            await db.execute(sql("UPDATE agents SET custom_permissions='[\"view_conversations\"]' WHERE id=:id"),
                             {"id": limited.id})
            chats = []
            for i, phone in enumerate([good, shared, one, offline, weak]):
                person = Person(display_name="Same display name")
                db.add(person)
                await db.flush()
                chat = Conversation(channel="messenger", external_id=f"repeat-work-{i}", person_id=person.id,
                                    intercept_mode="human", assigned_agent_id=staff.id)
                db.add(chat)
                db.add(Identifier(person_id=person.id, type="phone", value="+" + phone,
                                  confidence="weak" if phone == weak else "deterministic"))
                chats.append(chat)
            await db.flush()
            for chat in chats:
                db.add(Message(conversation_id=chat.id, direction="inbound", sender="user",
                               channel=chat.channel, external_id=chat.external_id, text="Can you help?", created_at=now))
            await db.commit()

            async def listed():
                page = await admin.list_conversations(tab="repeat_work", limit=20, db=db, agent=staff, request=request)
                return {r["id"] for r in page["items"]}

            first = chats[0]
            for read in (admin.repeat_work_summary(request, db, limited),
                         admin.repeat_work_purchases(first.id, request, db, limited),
                         admin.list_conversations(tab="repeat_work", limit=20, db=db, agent=limited, request=request)):
                with pytest.raises(HTTPException) as denied:
                    await read
                assert denied.value.status_code == 403
            assert not asked
            assert await listed() == {str(first.id)}
            assert asked == {good, shared, one, offline}
            assert await admin.repeat_work_summary(request, db, staff) == {"count": 1, "incomplete": True}
            history = await admin.repeat_work_purchases(first.id, request, db, staff)
            assert {r["hub_id"] for r in history["purchases"]} == {701, 704}
            assert await admin.repeat_work_purchases(chats[1].id, request, db, staff) is None
            await admin.mark_conversation_read(first.id, request, db, staff)
            assert await listed() == {str(first.id)}

            def after_customer(direction="outbound", sender="human_agent", media=None, offset=1):
                db.add(Message(conversation_id=first.id, direction=direction, sender=sender, media_type=media,
                               channel=first.channel, external_id=first.external_id, text="Follow through",
                               created_at=now + timedelta(seconds=offset)))

            after_customer(media="note")
            await db.commit()
            assert await listed() == {str(first.id)}
            after_customer(offset=2)
            await db.commit()
            assert await listed() == set()
            after_customer(direction="inbound", sender="user", offset=3)
            await db.commit()
            assert await listed() == {str(first.id)}
            await release_conversation(db, str(first.id), staff)
            assert await listed() == set()

    asyncio.run(run())


def test_inbox_reply_deadline_tracks_the_customers_latest_inbound(env, world, monkeypatch):
    from app.models.person import Identity

    async def run():
        now = datetime.now(timezone.utc)
        inbound = now - timedelta(hours=25)
        async with env.maker() as db:
            staff = await db.get(Agent, UUID(world["ann"]))
            person = Person(display_name="Fixture Customer")
            db.add(person)
            await db.flush()
            chat = Conversation(channel="messenger", external_id="123", person_id=person.id, intercept_mode="human")
            fb = Conversation(channel="facebook", external_id="124", person_id=person.id)
            db.add_all([chat, fb, Identity(channel="messenger", external_id="123", person_id=person.id,
                                          raw_profile={"page_id": "4421"})])
            await db.flush()
            for direction, sender, at in [("inbound", "user", inbound), ("outbound", "ai", now - timedelta(minutes=2))]:
                db.add(Message(channel=chat.channel, external_id=chat.external_id, conversation_id=chat.id,
                               direction=direction, sender=sender, created_at=at, text="Fixture message"))
            await db.commit()

            async def listed():
                page = await admin.list_conversations(limit=25, db=db, agent=staff)
                return {row["id"]: row for row in page["items"]}

            monkeypatch.setattr(admin.settings, "meta_human_agent_approved", False)
            rows = await listed()
            assert datetime.fromisoformat(rows[str(chat.id)]["staff_reply_until"]) == inbound + timedelta(hours=24)
            assert rows[str(chat.id)]["staff_unanswered"] == 0
            assert rows[str(fb.id)]["staff_reply_until"] is None
            monkeypatch.setattr(admin.settings, "meta_human_agent_approved", True)
            rows = await listed()
            assert datetime.fromisoformat(rows[str(chat.id)]["staff_reply_until"]) == inbound + timedelta(days=7)
            link = await admin.conversation_direct_link(str(chat.id), db, staff)
            assert "asset_id=4421" in link["url"] and "selected_item_id=123" in link["url"]
            db.add(Message(channel=chat.channel, external_id=chat.external_id, conversation_id=chat.id,
                           direction="inbound", sender="user", created_at=now - timedelta(minutes=1), text="New question"))
            await db.commit()
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
            assert (await admin.mark_conversation_read(chat.id, request, db, staff))["was_unread"]
            after_read = (await listed())[str(chat.id)]
            assert after_read["unread"] == 0 and after_read["staff_unanswered"] == 1

    asyncio.run(run())


def test_pending_needs_a_real_customer_statement_even_without_a_timeline_event(env, world):
    async def run():
        async with env.maker() as db:
            chat = Conversation(channel="messenger", external_id="claims")
            db.add(chat)
            await db.flush()
            for body, sender, direction, kind, caption in [
                ("I have paid", "user", "inbound", None, None),
                ("image", "user", "inbound", "image", "Nimelipa"),
                ("I have paid", "user", "inbound", "image", None),
                ("I have paid", "ai", "outbound", None, None),
                ("I have paid", "user", "inbound", "note", None),
                ("Can I pay tomorrow?", "user", "inbound", None, None),
                ("Here is my payment receipt", "user", "inbound", None, None),
                ("Je viens d'effectuer le paiement pour les deux articles.", "user", "inbound", None, None),
                ("J'ai envoyé l'argent hier.", "user", "inbound", None, None),
                ("Je vais effectuer le paiement demain.", "user", "inbound", None, None),
                ("J'ai envoyé les photos.", "user", "inbound", None, None),
            ]:
                db.add(Message(conversation_id=chat.id, direction=direction, sender=sender,
                               channel=chat.channel, external_id=chat.external_id, text=body,
                               media_type=kind, media_caption=caption))
            await db.commit()
            claims = await inbox_payments._claims(db)
            assert sorted(r["quote"] for r in claims) == [
                "I have paid", "J'ai envoyé l'argent hier.",
                "Je viens d'effectuer le paiement pour les deux articles.", "Nimelipa",
            ]
            assert all(r["conversation_id"] == str(chat.id) for r in claims)
            page = await inbox_payments.payment_page(db, None, None, False)
            assert {row["claim_id"] for row in page["items"]} == {row["claim_id"] for row in claims}
            assert all(not row.get("hub_id") for row in page["items"])
    asyncio.run(run())
