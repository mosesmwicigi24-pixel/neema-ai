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
            for where, ids in [({"queue": "needs"}, [mine.id]), ({"queue": "due"}, [theirs.id]),
                               ({"owner": "team"}, [theirs.id]), ({"owner": "yours", "tab": "read"}, []),
                               ({"queue": "due", "channel": "messenger"}, [])]:
                page = await admin.list_conversations(limit=10, db=db, agent=staff, **where)
                assert [r["id"] for r in page["items"]] == [str(i) for i in ids]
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
