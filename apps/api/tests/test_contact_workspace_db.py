import asyncio
import json
from types import SimpleNamespace
from uuid import UUID
import pytest
from fastapi import HTTPException
from sqlalchemy import select, text

from app.models.agent import Agent
from app.models.message import Message
from app.models.person import Identifier, Person
from app.models.user import User
from app.routers import crm
from app.routers import admin
from app.services import identity, purchase_history
from app.services.identity import resolve_person_id_for_wa_id
from tests import test_calls_db as calls, test_security_db as security

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = calls.pytestmark


def test_private_contact_observations_reach_a_profile_without_replying(env, world, monkeypatch):
    from app.models.conversation import Conversation
    from app.routers import meta_webhook
    from app.services import reported_contact
    from app.services.channel import get_or_create_conversation

    handle = "990000000000002200"
    legacy_handle = "990000000000002201"
    number = "+25769000001"
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
    history_calls = []

    for ambiguous in ("My phone is 0712345678", "My phone is +12025550143 or +12025550159",
                      "M-Pesa receipt +12025550143", "Call the driver on +12025550143",
                      "https://wa.me/+12025550143", "My phone is +12025550159000000"):
        assert reported_contact.extract(ambiguous, channel="messenger") == {}
    assert reported_contact.extract(f"{number} number yangu", channel="facebook") == {}

    async def hub_history(redis, phones):
        history_calls.append(phones)
        return {"status": "none", "orders": []}

    async def no_provider_profile(*args):
        return {"name": "Fixture Contact"}

    monkeypatch.setattr(meta_webhook, "_dm_profile", no_provider_profile)
    monkeypatch.setattr(meta_webhook.settings, "meta_agent_reply", False)
    monkeypatch.setattr(purchase_history, "read", hub_history)

    async def run():
        async with env.maker() as db:
            agent = await db.get(Agent, UUID(world["ann"]))
            person = await identity.resolve_or_create_person(db, "messenger", handle)
            chat = await get_or_create_conversation(db, "messenger", handle, person_id=person.person_id)
            before = (await admin._conversation_rows(db, conv_id=chat.id))[0]
            assert not before["reported_phone"]
            for mid, content, extra in (
                ("fixture-forwarded", "My phone is +1 202 555 0143", {"is_forwarded": True}),
                ("fixture-contact", f"{number} number yangu tafadhali naomba tuongeye", {}),
                ("fixture-email", "My email is contact@example.invalid", {}),
            ):
                payload = {"entry": [{"id": "1001", "messaging": [{
                    "sender": {"id": handle}, "message": {"mid": mid, "text": content, **extra},
                }]}]}
                await meta_webhook._capture_events(db, "messenger", payload)
                await meta_webhook._capture_events(db, "messenger", payload)
                if extra:
                    assert not reported_contact.values((await db.get(Person, person.person_id)).state)
            row = (await admin._conversation_rows(db, conv_id=chat.id))[0]
            assert row["profile_updated_at"] != before["profile_updated_at"]
            assert row["reported_phone"] == number and not row["contact_phone"]
            profile = await crm.get_customer(handle, request, db, agent, "messenger")
            assert profile["reported_contact"] == {"phone": number, "email": "contact@example.invalid"}
            assert profile["phone"] is None and profile["email"] is None
            assert not any(number.lstrip("+") in [p.lstrip("+") for p in phones] for phones in history_calls)
            assert not (await db.scalars(select(Identifier).where(Identifier.person_id == person.person_id))).all()

            legacy = await identity.resolve_or_create_person(db, "instagram", legacy_handle)
            legacy_chat = await get_or_create_conversation(db, "instagram", legacy_handle, person_id=legacy.person_id)
            public = Conversation(channel="facebook", external_id="fixture-public", person_id=legacy.person_id)
            db.add(public)
            await db.flush()
            for conv, direction, sender, content in (
                (legacy_chat, "inbound", "user", "My phone is +1 202 555 0159"),
                (legacy_chat, "outbound", "ai", "My email is sample-shop@example.invalid"),
                (public, "inbound", "user", "My email is public@example.invalid"),
            ):
                db.add(Message(channel=conv.channel, conversation_id=conv.id, person_id=legacy.person_id,
                               direction=direction, sender=sender, text=content))
            await db.commit()
            old = await crm.get_customer(legacy_handle, request, db, agent, "instagram")
            assert old["reported_contact"] == {"phone": "+12025550159"}
            assert not reported_contact.values((await db.get(Person, legacy.person_id)).state)

    asyncio.run(run())


def test_account_only_contact_details_and_linked_call_history(env, world, monkeypatch):
    from app.agent.tools import ToolContext, _capture_contact
    from app.models.call import Call
    from app.services import wa_native
    from app.services.channel import get_or_create_conversation

    account = "KE." + "Sample" * 16
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
    monkeypatch.setattr("app.core.config.settings.anthropic_api_key", "")

    async def run():
        async with env.maker() as db:
            agent = await db.get(Agent, UUID(world["ann"]))
            await wa_native._store_account_message(db, env.redis, {
                "wa_id": account, "wamid": "wamid.contact.fixture", "name": "Alex",
                "type": "text", "contact_profile": {"account_id": account, "name": "Alex"},
            }, "My name is Alex Rivera", None, None)
            wa = await identity._select_identity(db, "whatsapp", account)
            chat = await get_or_create_conversation(db, "whatsapp", account, person_id=wa.person_id)
            assert await admin.conversation_call_history_availability(chat.id, db, agent) == {"has_calls": False}
            profile = await crm.get_customer(account, request, db, agent, "whatsapp")
            assert profile["phone"] is None and profile["country_iso"] is None
            assert profile["name"] == "Alex Rivera"
            assert profile["linked_identities"][0]["profile"]["name"] == "Alex"

            ctx = ToolContext(db=db, redis=env.redis, wa_id=account)
            await _capture_contact({"phone": "0712345678"}, ctx)
            profile = await crm.get_customer(account, request, db, agent, "whatsapp")
            assert profile["phone"] is None and profile["country_iso"] is None
            assert profile["captured_phones"] == [
                {"number": "+254712345678", "verified": False, "source": "whatsapp_capture", "assumed": True},
            ]
            await _capture_contact({"city": "Kampala", "email": "alex@example.invalid",
                                    "delivery_location": "42 Fixture Street, Entebbe",
                                    "postal_code": "001"}, ctx)
            await crm.update_customer(account, {"city": "Kampala Central"}, db, agent, "whatsapp")
            await _capture_contact({"city": "Entebbe", "email": "not an email"}, ctx)
            profile = await crm.get_customer(account, request, db, agent, "whatsapp")
            assert profile["email"] == "alex@example.invalid"
            assert profile["contact_details"]["city"] == "Kampala Central"
            assert profile["contact_details"]["delivery_location"] == "42 Fixture Street, Entebbe"
            assert profile["contact_details"]["postal_code"] == "001"
            await crm.update_customer(account, {"location": "Kampala"}, db, agent, "whatsapp")
            await _capture_contact({"location": "Mombasa"}, ctx)
            assert (await crm.get_customer(account, request, db, agent, "whatsapp"))["location"] == "Kampala"
            await crm.update_customer(account, {"location": ""}, db, agent, "whatsapp")
            await _capture_contact({"location": "Nairobi"}, ctx)
            profile = await crm.get_customer(account, request, db, agent, "whatsapp")
            assert profile["location"] == "Nairobi"
            assert profile["contact_details"]["delivery_location"] == "42 Fixture Street, Entebbe"
            # The staff-confirmed Uganda geography remains authoritative until
            # corrected. Once Kenya is confirmed, the same prior assumed number
            # must become visible without creating another identifier.
            await crm.update_customer(account, {"country": "Kenya"}, db, agent, "whatsapp")
            await _capture_contact({"phone": "0712345678"}, ctx)
            profile = await crm.get_customer(account, request, db, agent, "whatsapp")
            assert profile["phone"] == "+254712345678"
            assert profile["captured_phones"] == [
                {"number": "+254712345678", "verified": False, "source": "whatsapp_capture"}
            ]

            db.add(Call(call_id="fixture-related-call", channel="messenger", external_id="7291045",
                        person_id=wa.person_id, direction="inbound", status="completed"))
            await db.commit()
            assert await admin.conversation_call_history_availability(chat.id, db, agent) == {"has_calls": True}
            await db.execute(text("UPDATE agents SET custom_permissions = '[\"view_catalog\"]' WHERE id = :id"),
                             {"id": agent.id})
            await db.commit()
            for read in (admin.conversation_call_history_availability, admin.conversation_call_history):
                with pytest.raises(HTTPException) as denied:
                    await read(chat.id, db=db, agent=agent)
                assert denied.value.status_code == 403

    asyncio.run(run())


def test_contact_persistence_and_guarded_hub_data(env, world, monkeypatch):
    phone = "12025550153"
    facebook = "990000000000000099"
    messenger = facebook  # Facebook and Messenger receive the same page-scoped ID.
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
    matches = {phone: [91]}
    hub_reads = []
    # The calling fixture replaces this resolver so call tests can use synthetic numbers.
    monkeypatch.setattr(identity, "resolve_person_id_for_wa_id", resolve_person_id_for_wa_id)

    async def hub_history(redis, phones):
        return {"status": "none", "orders": [], "customer_matches": matches}

    async def hub_contact(customer_id, phones):
        hub_reads.append((customer_id, phones))
        return "available", {"customer_number": "TEST-91", "addresses": [{"address_type": "shipping", "city": "Fixture City"}]}

    async def permissions_of(db, agent):
        return {"view_conversations", "view_orders"} if agent.id == UUID(world["ann"]) else {"view_conversations"}

    monkeypatch.setattr(purchase_history, "read", hub_history)
    monkeypatch.setattr(crm.hub_client, "fetch_customer_contact", hub_contact)
    monkeypatch.setattr("app.core.permissions.permissions_of", permissions_of)

    async def run():
        async with env.maker() as db:
            ann = await db.get(Agent, UUID(world["ann"]))
            ben = await db.get(Agent, UUID(world["ben"]))
            wa = await identity.resolve_or_create_person(db, "whatsapp", phone)
            fb = await identity.resolve_or_create_person(db, "facebook", facebook)
            msg = await identity.resolve_or_create_person(db, "messenger", messenger)
            assert fb.person_id == msg.person_id != wa.person_id
            person = await db.get(Person, wa.person_id)
            db.add_all([
                User(wa_id=phone, person_id=person.id, name="Fixture Customer"),
                Identifier(person_id=msg.person_id, type="phone", value="+12025550177",
                           confidence="self_reported", source="messenger_capture"),
            ])
            await db.commit()

            redis = env.redis
            await redis.set("waref:9F2A7C", json.dumps({"channel": "messenger", "external_id": messenger}))
            assert not await identity.reconcile_waref(db, redis, phone, "I use +12025550177")
            assert fb.person_id != wa.person_id
            assert await identity.reconcile_waref(db, redis, phone, "My handoff (ref 9F2A7C)")
            assert not await identity.reconcile_waref(db, redis, phone, "My handoff (ref 9F2A7C)")

            await crm.update_customer(facebook, {"city": " Test City ", "region": "Test District",
                "location": "Test area", "country": "United States", "email": "local@example.invalid",
                "alternate_phone": "+12025550170", "postal_code": "00001",
                "address_line1": "42 Fixture Street"}, db, ann, "facebook")
            for key, channel in ((phone, "whatsapp"), (facebook, "facebook"), (messenger, "messenger")):
                result = await crm.get_customer(key, request, db, ann, channel)
                assert result["email"] == "local@example.invalid"
                assert result["location"] == "Test area"
                assert result["contact_details"]["city"] == "Test City"
                assert result["contact_details"]["postal_code"] == "00001"
                assert result["country_iso"] == "US"
                assert len(result["linked_identities"]) == 3
                assert result["captured_phones"] == [
                    {"number": "+12025550177", "verified": False, "source": "messenger_capture"},
                ]
                assert "hub_contact" not in result
                assert result["hub_contact_status"] == "verification_required"
            assert not hub_reads

            db.add(Message(wa_id=phone, channel="whatsapp", sender="user", direction="inbound",
                           person_id=person.id, text="Fictional message"))
            await db.commit()
            result = await crm.get_customer(messenger, request, db, ann, "messenger")
            assert result["hub_contact"]["addresses"][0]["city"] == "Fixture City"
            assert result["hub_contact_status"] == "available"
            assert hub_reads == [(91, {phone})]
            result = await crm.get_customer(messenger, request, db, ben, "messenger")
            assert "hub_contact" not in result
            assert "hub_contact_status" not in result
            matches[phone] = [91, 92]
            result = await crm.get_customer(messenger, request, db, ann, "messenger")
            assert "hub_contact" not in result
            assert result["hub_contact_status"] == "multiple_matches"
            assert len(hub_reads) == 1
            matches[phone] = []
            result = await crm.get_customer(messenger, request, db, ann, "messenger")
            assert result["hub_contact_status"] == "no_match"
            matches.clear()
            result = await crm.get_customer(messenger, request, db, ann, "messenger")
            assert result["hub_contact_status"] == "lookup_incomplete"
            assert len(hub_reads) == 1

            with pytest.raises(HTTPException) as error:
                await crm.update_customer(facebook, {"city": "x" * 121}, db, ann, "facebook")
            assert error.value.status_code == 422
            await crm.update_customer(messenger, {"city": "", "email": ""}, db, ann, "messenger")
            result = await crm.get_customer(phone, request, db, ann, "whatsapp")
            assert not result["contact_details"]["city"] and not result["email"]

            archived = Person(merged_into_id=person.id,
                              state={"contact_details": {"address_line2": "Merged fixture address"}})
            db.add(archived)
            await db.commit()
            merged = await crm.get_customer(phone, request, db, ann, "whatsapp")
            assert merged["contact_details"]["address_line2"] == "Merged fixture address"
            archived.merged_into_id = None
            await db.commit()
            separated = await crm.get_customer(phone, request, db, ann, "whatsapp")
            assert separated["contact_details"]["address_line2"] is None

    asyncio.run(run())


def test_hub_contact_projection_rechecks_current_phone(monkeypatch):
    import httpx
    from app.core.config import settings

    phone = "12025550153"
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.invalid")
    monkeypatch.setattr(settings, "hub_api_token", "fixture")
    customer = {
        "id": 91, "customer_number": "TEST-91", "first_name": "Fixture",
        "phone": "+12025550153", "email": "noemail+fixture@placeholder.local",
        "tax_id": "internal", "notes": "internal", "preferred_language": "en",
        "addresses": [{
            "address_type": "shipping", "address_line1": "42 Fixture Street",
            "city": "Fixture City", "is_default": True,
            "delivery_instructions": "internal", "latitude": "1.0",
        }],
    }

    status_code = 200

    class Hub:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, url, **kwargs):
            assert url.endswith("/customers/91")
            return httpx.Response(status_code, json={"customer": customer}, request=httpx.Request("GET", url))

    monkeypatch.setattr(crm.hub_client.httpx, "AsyncClient", Hub)
    status, contact = asyncio.run(crm.hub_client.fetch_customer_contact(91, {phone}))
    assert status == "available"
    assert contact == {
        "customer_number": "TEST-91", "first_name": "Fixture", "phone": "+12025550153",
        "addresses": [{
            "address_type": "shipping", "address_line1": "42 Fixture Street",
            "city": "Fixture City", "is_default": True,
        }],
    }
    customer["phone"] = "+12025550177"
    assert asyncio.run(crm.hub_client.fetch_customer_contact(91, {phone})) == ("details_unverified", None)
    status_code = 403
    assert asyncio.run(crm.hub_client.fetch_customer_contact(91, {phone})) == ("access_restricted", None)
    status_code = 503
    assert asyncio.run(crm.hub_client.fetch_customer_contact(91, {phone})) == ("unavailable", None)


def test_national_reply_is_visible_without_an_ai_turn(env, world, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.routers import meta_webhook
    from app.services import geography, reported_contact
    from app.services.channel import get_or_create_conversation

    async def no_provider(*args):
        return {}

    async def hub_history(redis, phones):
        assert "+254712345678" not in phones
        return {"status": "none", "orders": []}

    monkeypatch.setattr(meta_webhook, "_dm_profile", no_provider)
    monkeypatch.setattr(meta_webhook.settings, "meta_agent_reply", False)
    monkeypatch.setattr(purchase_history, "read", hub_history)
    handle = "990000000000004846"

    async def run():
        async with env.maker() as db:
            ident = await identity.resolve_or_create_person(db, "messenger", handle)
            chat = await get_or_create_conversation(db, "messenger", handle, person_id=ident.person_id)
            person = await db.get(Person, ident.person_id)
            await geography.place(db, person, [("probable_country", "KE",
                                                {"by": "stated", "confidence": "high"})])
            db.add(Message(channel="messenger", conversation_id=chat.id, person_id=person.id,
                           direction="outbound", sender="ai", text="Which WhatsApp number can we reach you on?",
                           created_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
            await db.commit()
            payload = {"entry": [{"id": "fixture-page", "messaging": [
                {"sender": {"id": handle}, "message": {"mid": "fixture-local-contact", "text": "0712345678"}}
            ]}]}
            await meta_webhook._capture_events(db, "messenger", payload)
            await meta_webhook._capture_events(db, "messenger", payload)
            await db.refresh(person)
            assert reported_contact.values(person.state)["phone"] == "+254712345678"
            row = (await admin._conversation_rows(db, conv_id=chat.id))[0]
            assert row["reported_phone"] == "+254712345678"
            agent = await db.get(Agent, UUID(world["ann"]))
            request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))
            profile = await crm.get_customer(handle, request, db, agent, "messenger")
            assert profile["reported_contact"]["phone"] == "+254712345678"
            assert not profile["phone"]
            assert not (await db.scalars(select(Identifier).where(Identifier.person_id == person.id))).all()

    asyncio.run(run())


def test_historical_contact_preview_is_read_only(env, world):
    from app.jobs.audit_contact_evidence import preview
    from app.services.channel import get_or_create_conversation
    from app.services.reported_contact import values

    async def run():
        async with env.maker() as db:
            holder = await identity.resolve_or_create_person(db, "instagram", "990000000000004847")
            chat = await get_or_create_conversation(db, "instagram", holder.external_id, person_id=holder.person_id)
            person = await db.get(Person, holder.person_id)
            db.add(Message(channel="instagram", person_id=person.id, conversation_id=chat.id,
                           direction="inbound", sender="user", text="My phone is +1 202 555 0159"))
            await db.commit()
            before = dict(person.state or {})
            result = await preview(db, limit=100)
            assert result["recoverable_phone"] >= 1
            assert not result["has_more"] or result["next_cursor"]
            await db.refresh(person)
            assert person.state == before
            assert not values(person.state)
            # The explicit apply mode is tested only against this fictional
            # person. It never creates identity keys or overwrites current facts.
            cursor = UUID(int=person.id.int - 1)
            applied = await preview(db, limit=1, after=cursor, apply=True)
            assert applied["updated_profiles"] == 1
            await db.refresh(person)
            assert values(person.state)["phone"] == "+12025550159"
            assert person.state["reported_contact"]["phone"]["message_id"]
            assert not (await db.scalars(select(Identifier).where(Identifier.person_id == person.id))).all()
            assert (await preview(db, limit=1, after=cursor, apply=True))["updated_profiles"] == 0
    asyncio.run(run())


def test_existing_named_meta_profile_enrichment_persists_available_fields(env, world, monkeypatch):
    from app.services import meta_enrich
    handle = "990000000000004848"
    calls = []

    async def provider(external_id, channel, *, page_id=None):
        calls.append(external_id)
        if external_id == handle:
            return {"name": "Fixture Name", "username": "fixture_name", "locale": "sw_KE"}
        return {}

    monkeypatch.setattr(meta_enrich, "fetch_profile", provider)

    async def run():
        async with env.maker() as db:
            ident = await identity.resolve_or_create_person(
                db, "instagram", handle, display_name="Fixture Name", raw_profile={"page_id": "fixture"})
            await db.commit()
            await meta_enrich.backfill_unknown_profiles(db, limit=100)
            await db.refresh(ident)
            assert ident.raw_profile["contact_profile"] == {
                "name": "Fixture Name", "username": "fixture_name", "locale": "sw_KE"}
            assert ident.raw_profile["page_id"] == "fixture"
            await meta_enrich.backfill_unknown_profiles(db, limit=100)
            assert calls.count(handle) == 1
    asyncio.run(run())
