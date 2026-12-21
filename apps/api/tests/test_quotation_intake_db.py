"""Formal quotation requests through the WhatsApp scheduler and the staff API."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

import test_security_db

pytestmark = test_security_db.pytestmark
client = test_security_db.client
fresh_db = test_security_db.fresh_db
world = test_security_db.world


def test_quote_intent_excludes_existing_documents_and_negation():
    from app.services.quotation_intake import classify_request

    assert classify_request("Make a quote for both gold and silver including cups")
    assert classify_request("Send a quotation for the following specifications:\n8 trays\n350 cups")
    assert not classify_request("Can you resend my quotation?")
    assert not classify_request("Send me a copy of QUO-2026-0042")
    assert not classify_request("Do not send a quotation")
    assert not classify_request("Send the catalogue PDF please")
    assert classify_request("Please add a kettle to quote QUO-2026-0042") == "change"
    assert classify_request("I accept QUO-2026-0042") == "accept"
    assert classify_request("I accept the quote. Remove the gold tray from the quote.") == "change"
    assert not classify_request("I do not accept QUO-2026-0042")
    assert not classify_request("Please send the invoice for QUO-2026-0042")


@pytest.mark.parametrize("outcome_unknown", [False, True])
def test_quote_request_is_one_work_item_and_one_acknowledgement(
    fresh_db, world, client, monkeypatch, outcome_unknown,
):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.agent import runtime
    from app.core.config import settings
    from app.core.security import create_access_token
    from app.models.conversation import Conversation, InterceptMode
    from app.models.message import Message, MsgDirection, MsgSender
    from app.models.person import Person
    from app.services import messaging, quotation_intake, wa_native

    monkeypatch.setattr(settings, "hub_quotation_intake_enabled", True)
    engine = create_async_engine(fresh_db.replace("postgresql+psycopg2", "postgresql+asyncpg"),
                                 poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.AsyncSessionLocal", sessions)
    send = AsyncMock(return_value="wamid.fictional-quote")
    if outcome_unknown:
        send.side_effect = messaging.SendOutcomeUnknown("Fictional provider timeout")
    monkeypatch.setattr(messaging, "_send_waba", send)
    request = "Send a quotation for 8 trays, 350 cups, 1 kettle, and a 1-litre refiller. Quote both gold and silver."
    phone = "12025550148"

    async def simulate():
        async with sessions() as db:
            person = Person(display_name="Fictional Client")
            db.add(person)
            await db.flush()
            conversation = Conversation(wa_id=phone, person_id=person.id)
            db.add(conversation)
            await db.flush()
            message = Message(conversation_id=conversation.id, person_id=person.id,
                              wa_id=phone, direction=MsgDirection.inbound,
                              sender=MsgSender.user, text=request)
            db.add(message)
            await db.commit()
        await asyncio.gather(*(wa_native._reply_after_debounce(
            None, phone, None, request, None, str(message.id)) for _ in range(2)))
        async with sessions() as db:
            persisted = await db.get(Conversation, conversation.id)
            assert persisted.intercept_mode == InterceptMode.human
            outbound = (await db.scalars(sa.select(Message).where(
                Message.conversation_id == conversation.id,
                Message.direction == MsgDirection.outbound))).all()
            reply, = outbound
            assert reply.text == quotation_intake.ACKNOWLEDGEMENTS["request"]
            assert (reply.raw_meta.get("delivery") == {"status": "unknown"}) == outcome_unknown
        later = (
            "Remove the kettle from quotation QUO-2026-0042",
            "I accept quotation QUO-2026-0042",
        )
        inbound_ids = []
        for text in later:
            async with sessions() as db:
                inbound = Message(conversation_id=conversation.id, person_id=person.id,
                                  wa_id=phone, direction=MsgDirection.inbound,
                                  sender=MsgSender.user, text=text)
                db.add(inbound)
                await db.commit()
                inbound_ids.append(str(inbound.id))
            await wa_native._reply_after_debounce(None, phone, None, text, None, inbound_ids[-1])
        await engine.dispose()
        return str(conversation.id), list(zip((request, *later), (str(message.id), *inbound_ids)))

    conversation_id, requests = asyncio.run(simulate())
    assert send.await_count == 1

    def headers(user):
        return {"Authorization": "Bearer " + create_access_token(world[user])}

    path = "/api/admin/conversations/pending-quotations"
    response = client.get(path, headers=headers("admin"))
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    task, = response.json()["items"]
    assert task["conversation_id"] == conversation_id
    assert task["name"] == "Fictional Client"
    assert task["request"] == "\n\n".join(text for text, _ in requests)
    assert task["reason"] == quotation_intake.REASONS["change"]

    complete = f'{path}/{task["id"]}/complete'
    assert client.post(complete, headers=headers("readonly")).status_code == 403
    assert not any(action["id"] == task["id"] for action in client.get(
        "/api/admin/actions?status=all", headers=headers("admin")).json()["actions"])
    assert client.post(complete, headers=headers("admin")).status_code == 200
    assert client.post(complete, headers=headers("admin")).status_code == 200
    for text, message_id in requests:
        assert asyncio.run(runtime.schedule_reply(None, phone, text, None, inbound_ids=[message_id]))
    assert client.get(path, headers=headers("admin")).json()["count"] == 0
    assert send.await_count == 1


def test_expired_or_paused_chat_does_not_create_quote_work(fresh_db, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.models.conversation import Conversation, InterceptMode
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import messaging, quotation_intake

    engine = create_async_engine(fresh_db.replace("postgresql+psycopg2", "postgresql+asyncpg"),
                                 poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.AsyncSessionLocal", sessions)
    send = AsyncMock()
    monkeypatch.setattr(messaging, "_send_waba", send)
    request = "Please prepare a quotation for 2 silver trays."

    async def simulate():
        now = datetime.now(timezone.utc)
        for key, mode, when in (("12025550150", InterceptMode.ai, now - timedelta(hours=25)),
                                ("12025550151", InterceptMode.paused, now)):
            async with sessions() as db:
                conversation = Conversation(wa_id=key, intercept_mode=mode)
                db.add(conversation)
                await db.flush()
                message = Message(conversation_id=conversation.id, wa_id=key, created_at=when,
                                  direction=MsgDirection.inbound, sender=MsgSender.user, text=request)
                db.add(message)
                await db.commit()
            assert not await quotation_intake.route_whatsapp(None, key, request, [str(message.id)], "request")
        await engine.dispose()

    asyncio.run(simulate())
    send.assert_not_awaited()


def test_explicit_hub_quote_revision_and_invoice_use_same_conversation(fresh_db, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    from app.core.config import settings
    from app.models.conversation import Conversation
    from app.models.message import Message, MsgDirection, MsgSender
    from app.models.person import Person
    from app.services import messaging, quotation_automation, wa_native

    engine = create_async_engine(fresh_db.replace("postgresql+psycopg2", "postgresql+asyncpg"),
                                 poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr("app.database.AsyncSessionLocal", sessions)
    monkeypatch.setattr(settings, "hub_quotation_intake_enabled", True)
    monkeypatch.setattr(settings, "hub_quotation_automation_enabled", True)
    monkeypatch.setattr(settings, "hub_api_token", "local-test-only")
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.invalid")
    monkeypatch.setattr(settings, "hub_outlet_id", 34)
    send = AsyncMock(side_effect=["wamid.quote", "wamid.revision", "wamid.invoice"])
    monkeypatch.setattr(messaging, "_send_waba", send)

    quote_number = "QUO-2026-0042"
    order_items = [{"sku": "TRAY-01", "quantity": 2}]
    results = [
        {"quotation_id": 40, "quote_number": quote_number, "revision": 1, "status": "sent", "quote_token": "A" * 64},
        {"quotation_id": 40, "items": order_items, "revision": 1, "status": "sent", "outlet_id": 34, "currency": "KES"},
        {"quotation_id": 40, "quote_number": quote_number, "revision": 2, "status": "sent", "quote_token": "A" * 64},
        {"quotation_id": 40, "quote_number": quote_number, "revision": 2, "status": "converted",
         "invoice_number": "INV-2026-0007", "pay_token": "B" * 64},
    ]
    client = AsyncMock(side_effect=results)
    monkeypatch.setattr(quotation_automation, "_hub", client)
    phone = "254712000111"

    async def simulate():
        async with sessions() as db:
            person = Person(display_name="Fictional")
            db.add(person)
            await db.flush()
            conversation = Conversation(wa_id=phone, person_id=person.id)
            db.add(conversation)
            await db.commit()
        requests = (
            "Quote 2 x TRAY-01 for collection",
            f"Add 4 x CUP-03 to quote {quote_number} rev 1",
            f"I accept {quote_number} rev 2",
        )
        for request in requests:
            async with sessions() as db:
                inbound = Message(wa_id=phone, conversation_id=conversation.id, person_id=person.id,
                                  direction=MsgDirection.inbound, sender=MsgSender.user, text=request)
                db.add(inbound)
                await db.commit()
            await wa_native._reply_after_debounce(None, phone, None, request, None, str(inbound.id))
        await wa_native._reply_after_debounce(None, phone, None, requests[-1], None, str(inbound.id))
        await engine.dispose()
        return str(conversation.id), str(person.id)

    conversation_id, person_id = asyncio.run(simulate())
    calls = [call.args[1:] for call in client.await_args_list]
    assert len({key for key, _, _ in calls}) == 1
    assert [operation for _, operation, _ in calls] == ["write", "state", "write", "accept"]
    assert all(payload["conversation_id"] == conversation_id and payload["person_id"] == person_id
               for _, _, payload in calls)
    assert calls[2][2]["items"] == order_items + [{"sku": "CUP-03", "quantity": 4}]
    assert calls[3][2]["expected_revision"] == 2
    assert [call.args[0] for call in send.await_args_list] == [phone, phone, phone]
    assert "INV-2026-0007" in send.await_args_list[-1].args[1]
