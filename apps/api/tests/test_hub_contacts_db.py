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


def test_whatsapp_introduction_queues_before_any_reply(env, world, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.services import wa_native

    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")
    monkeypatch.setattr(hub_contacts, "AsyncSessionLocal", env.maker)

    async def run():
        phone = "254711000917"
        payload = {"entry": [{"changes": [{"field": "messages", "value": {
            "messages": [{"from": phone, "id": "fixture-intro-1", "type": "text",
                          "text": {"body": "My name is Nora Fixture."}}],
        }}]}]}
        event, = wa_native.parse_events(payload)
        event["wake"] = False
        await wa_native._ingest_one(event, env.redis)

        async with env.maker() as db:
            message = await db.scalar(select(Message).where(Message.wa_id == phone))
            person = await db.get(Person, message.person_id)
            assert person.display_name == "Nora Fixture"
            assert person.state[hub_contacts.KEY]["status"] == "pending"
            assert person.state[hub_contacts.KEY]["phone"] == "+" + phone
            revision = person.state[hub_contacts.KEY]["revision"]

        await wa_native._ingest_one(event, env.redis)
        await wa_native._ingest_one({**event, "wamid": "fixture-intro-2"}, env.redis)

        async def handler(request):
            assert request.url.path.endswith(str(person.id))
            return httpx.Response(200, json={"status": "linked", "customer_id": 41})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            assert await hub_contacts.drain_one(client)
            assert not await hub_contacts.drain_one(client)

        async with env.maker() as db:
            messages = (await db.scalars(select(Message).where(Message.wa_id == phone))).all()
            assert len(messages) == 2
            person = await db.get(Person, messages[0].person_id)
            assert person.state[hub_contacts.KEY]["revision"] == revision
            assert person.state[hub_contacts.KEY]["status"] == "linked"

    asyncio.run(run())


@pytest.mark.parametrize("channel", ["messenger", "instagram"])
def test_private_dm_introduction_without_a_verified_phone_enters_review(env, world, monkeypatch, channel):  # noqa: F811
    from sqlalchemy import select

    from app.routers import meta_webhook

    async def fake_profile(*args):
        return {"name": "Platform Fixture"}

    monkeypatch.setattr(meta_webhook, "_dm_profile", fake_profile)
    monkeypatch.setattr(hub_contacts.settings, "meta_agent_reply", False)
    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")

    async def run():
        handle = "7012345678901234"
        payload = {"entry": [{"id": "page-fixture", "messaging": [{
            "sender": {"id": handle},
            "message": {"mid": "fixture-dm", "text": "My name is Nora Fixture."},
        }]}]}
        async with env.maker() as db:
            await meta_webhook._capture_events(db, channel, payload, env.redis)

        async with env.maker() as db:
            identity = await db.scalar(select(Identity).where(Identity.channel == channel, Identity.external_id == handle))
            person = await db.get(Person, identity.person_id)
            assert person.display_name == "Nora Fixture"
            assert person.state[hub_contacts.KEY]["status"] == "needs_phone"
            assert person.state[hub_contacts.KEY]["phone"] is None

    asyncio.run(run())


def test_native_introduction_keeps_unstated_staff_name_out_of_queue(env, world, monkeypatch):  # noqa: F811
    from app.services.messaging import _record_self_introduction

    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")

    async def run():
        async with env.maker() as db:
            state, _ = names.observe({}, "Nora Fixture", by="operator")
            person = Person(display_name="Nora Fixture", state=state)
            db.add(person)
            await db.flush()
            await _record_self_introduction(db, person.id, "My name is Helen Fixture.", sync_channel="messenger")
            assert person.display_name == "Nora Fixture"
            assert hub_contacts.KEY not in person.state

    asyncio.run(run())



def test_whatsapp_account_without_phone_enters_review(env, world, monkeypatch):  # noqa: F811
    from sqlalchemy import select

    from app.services import copilot, wa_native

    monkeypatch.setattr(copilot, "schedule_account_capture", lambda *args: None)
    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")

    async def run():
        account = "KE.ContactFixture"
        payload = {"entry": [{"changes": [{"field": "messages", "value": {
            "messages": [{"from_user_id": account, "id": "fixture-account-intro", "type": "text",
                          "text": {"body": "My name is Helen Fixture."}}],
        }}]}]}
        event, = wa_native.parse_events(payload)
        await wa_native._ingest_one(event, env.redis)
        async with env.maker() as db:
            identity = await db.scalar(select(Identity).where(Identity.channel == "whatsapp", Identity.external_id == account))
            person = await db.get(Person, identity.person_id)
            assert person.display_name == "Helen Fixture"
            assert person.state[hub_contacts.KEY]["status"] == "needs_phone"
            assert person.state[hub_contacts.KEY]["phone"] is None

    asyncio.run(run())


def test_contact_queue_failure_preserves_inbound_message_and_name(env, world, monkeypatch):  # noqa: F811
    from sqlalchemy import select, text

    from app.schemas.bridge import MessageDto
    from app.services.messaging import upsert_message

    async def unavailable(db, *args, **kwargs):
        await db.execute(text("SELECT 1 / 0"))

    monkeypatch.setattr(hub_contacts.settings, "hub_contact_sync_key", "neema-contact-test-credential-2026")
    monkeypatch.setattr(hub_contacts, "observe", unavailable)

    async def run():
        phone = "254711000918"
        async with env.maker() as db:
            await upsert_message(db, env.redis, MessageDto(wa_id=phone, text="My name is Grace Fixture."),
                                 verified_text=True)
        async with env.maker() as db:
            message = await db.scalar(select(Message).where(Message.wa_id == phone))
            person = await db.get(Person, message.person_id)
            assert person.display_name == "Grace Fixture"
            assert hub_contacts.KEY not in person.state

    asyncio.run(run())
