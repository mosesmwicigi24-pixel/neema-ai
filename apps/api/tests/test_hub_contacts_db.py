import asyncio
from uuid import UUID

import httpx
import pytest

from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.message import Message, MsgDirection, MsgSender
from app.models.person import Identity, Person
from app.routers.contact_confirmations import ContactReview, list_confirmations, retry_confirmation
from app.services import hub_contacts, names
from tests.test_calls_db import env, fresh_db, pytestmark, world  # noqa: F401


def test_agent_evidence_drives_queue_matching_permission_and_review(env, world, monkeypatch):  # noqa: F811 — reuse database fixtures
    from fastapi import HTTPException

    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")
    monkeypatch.setattr(hub_contacts.settings, "hub_api_url", "https://hub.example.test")
    monkeypatch.setattr(hub_contacts, "AsyncSessionLocal", env.maker)

    async def run():
        phone = "254711000909"
        async with env.maker() as db:
            state, _ = names.observe({}, "Nora Fixture", by="stated")
            person = Person(display_name="Nora Fixture", state=state)
            db.add(person)
            await db.flush()
            person_id = person.id
            chat = Conversation(channel="messenger", external_id="sim-user", person_id=person_id)
            db.add(chat)
            await db.flush()

            await hub_contacts.observe(db, person_id, channel="messenger", stated_name="Nora Fixture",
                                       words=("Something else entirely",))
            assert hub_contacts.KEY not in person.state
            await hub_contacts.observe(db, person_id, channel="messenger", public=True,
                                       stated_name="Nora Fixture", words=("Nora Fixture",))
            assert hub_contacts.KEY not in person.state
            await hub_contacts.observe(db, person_id, channel="messenger", stated_name="Nora Fixture",
                                       words=("My name is Nora Fixture",))
            assert person.state[hub_contacts.KEY]["status"] == "needs_phone"

            db.add(Identity(person_id=person_id, channel="whatsapp", external_id=phone))
            await hub_contacts.observe(db, person_id, channel="messenger")
            assert person.state[hub_contacts.KEY]["status"] == "needs_phone"
            db.add(Message(conversation_id=chat.id, channel="whatsapp", wa_id=phone, person_id=person_id,
                           text="Hello", direction=MsgDirection.inbound, sender=MsgSender.user))
            await hub_contacts.observe(db, person_id, channel="whatsapp")
            assert person.state[hub_contacts.KEY]["status"] == "pending"
            await db.commit()

        async def handler(request):
            import json
            assert request.method == "PUT"
            assert request.url.path.endswith(str(person_id))
            actual = json.loads(request.content)
            assert actual["phone"] == "+" + phone
            assert set(actual) == {"name", "phone", "confirmation"}
            if actual["confirmation"]:
                return httpx.Response(200, json={"status": "linked", "hub_name": "Nora Demo", "customer_id": 41})
            return httpx.Response(200, json={"status": "verify_name", "hub_name": "Nora Demo", "confirmation": "a" * 64})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            assert await hub_contacts.drain_one(client)
            assert not await hub_contacts.drain_one(client)
            async with env.maker() as db:
                staff = await db.get(Agent, UUID(world["boss"]))
                support = await db.get(Agent, UUID(world["ann"]))
                with pytest.raises(HTTPException) as denied:
                    await list_confirmations(0, db, support)
                assert denied.value.status_code == 403
                listed = (await list_confirmations(0, db, staff))["items"]
                assert len(listed) == 1
                assert listed[0]["status"] == "verify_name"
                assert listed[0]["hub_name"] == "Nora Demo"
                assert "confirmation" not in listed[0]
                review = ContactReview(revision=UUID(listed[0]["revision"]), use_hub_contact=True)
                await retry_confirmation(person_id, review, db, staff)
                with pytest.raises(HTTPException) as stale:
                    await retry_confirmation(person_id, review, db, staff)
                assert stale.value.status_code == 409
            assert await hub_contacts.drain_one(client)
        async with env.maker() as db:
            person = await db.get(Person, person_id)
            assert person.state[hub_contacts.KEY]["hub_customer_id"] == 41
            assert person.state[hub_contacts.KEY]["confirmed_by"] == world["boss"]
            assert person.display_name == "Nora Demo"
            staff = await db.get(Agent, UUID(world["boss"]))
            assert (await list_confirmations(0, db, staff))["items"] == []

    asyncio.run(run())
