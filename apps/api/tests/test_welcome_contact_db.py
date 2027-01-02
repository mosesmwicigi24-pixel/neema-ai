"""Prove the normal reply senders emit one contact card using fictional records."""

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import delete, select

from app.agent import runtime
from app.agent.llm import FakeLLM
from app.core.config import settings
from app.models.message import Message, MsgDirection, MsgSender
from app.services import messaging, meta_send, welcome_contact
from tests.test_calls_db import env, pytestmark  # noqa: F401
from tests.test_security_db import fresh_db  # noqa: F401

NUMBERS = ("+254727891989", "+254785490805")
WELCOME = "Praise God! Welcome to Bethany House. How can we serve you today?"
OLD_FOOTER = "Our official numbers are +254727891989 and +254785490805. Any other number is not from Bethany House."


@pytest.fixture
def outgoing(monkeypatch):
    sent = []

    async def waba(url, body):
        sent.append(("whatsapp", body))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.test.{len(sent)}"}]})

    async def messenger(path, body, what, page_id=None):
        assert page_id == "test-page"
        sent.append(("messenger", body))
        return {"message_id": f"mid.test.{len(sent)}"}

    monkeypatch.setattr(messaging, "_post_graph", waba)
    monkeypatch.setattr(meta_send, "_graph_post", messenger)
    monkeypatch.setattr(meta_send, "send_typing_on", AsyncMock())
    monkeypatch.setattr(settings, "official_numbers", ",".join(NUMBERS))
    monkeypatch.setattr(settings, "official_numbers_by_code", True)
    monkeypatch.setattr(runtime, "build_llm", lambda **kw: FakeLLM([{"text": f"{WELCOME}\n\n{OLD_FOOTER}"}]))
    monkeypatch.setattr(runtime, "_gate_turn_reply", AsyncMock(side_effect=lambda reply, **kw: (reply, [], "pass")))
    monkeypatch.setattr(runtime, "_is_echo", AsyncMock(return_value=False))
    monkeypatch.setattr("app.services.deals.scribe_update", AsyncMock())
    return sent


@pytest.mark.parametrize("channel,recipient", [
    ("whatsapp", "254700000169"),
    ("messenger", "23456789000000169"),
])
def test_first_welcome_is_followed_by_one_contact_card(env, outgoing, channel, recipient):  # noqa: F811
    async def send():
        if channel == "whatsapp":
            return await runtime._run_and_send(None, recipient, "Praise God. I need help.", hold_line=False)
        return await runtime._run_and_send_meta(
            None, channel, recipient, "Praise God. I need help.", page_id="test-page", hold_line=False)

    async def run():
        assert await send()
        assert len(outgoing) == 3
        first, second, third = [payload for _, payload in outgoing]
        text = first["text"]["body"] if channel == "whatsapp" else first["message"]["text"]
        note = second["text"]["body"] if channel == "whatsapp" else second["message"]["text"]
        assert text == WELCOME
        assert note.startswith("Save our contact") and "Any other number" not in note

        if channel == "whatsapp":
            assert third["type"] == "contacts" and third["to"] == recipient
            card, = third["contacts"]
            assert card["name"]["formatted_name"] == "Bethany House"
            assert tuple(item["phone"] for item in card["phones"]) == NUMBERS
        else:
            assert third["recipient"] == {"id": recipient}
            card, = third["message"]["attachment"]["payload"]["elements"]
            assert card["title"] == "Bethany House"
            assert tuple(btn["payload"] for btn in card["buttons"]) == NUMBERS
            assert all(btn["type"] == "phone_number" for btn in card["buttons"])

        assert await send()
        assert len(outgoing) == 4
        async with env.maker() as db:
            messages = (await db.scalars(select(Message).where(
                Message.channel == channel, Message.external_id == recipient,
                Message.direction == MsgDirection.outbound,
            ).order_by(Message.created_at))).all()
            assert len(messages) == 4
            assert messages[2].raw_meta["contacts"] == [{"name": "Bethany House", "phones": list(NUMBERS)}]
            # Clearing messages doesn't rearm the contact card.
            await db.execute(delete(Message).where(Message.external_id == recipient))
            await db.commit()
        assert await send()
        assert len(outgoing) == 5

    asyncio.run(run())


def test_phone_aliases_claim_a_single_attempt(env):  # noqa: F811
    async def reserve(number):
        async with env.maker() as db:
            claimed = await welcome_contact.reserve(db, "whatsapp", number)
            await db.commit()
            return claimed

    async def run():
        # WhatsApp's retired Mexican mobile prefix and the modern E.164 form.
        first = await asyncio.gather(reserve("5215512345678"), reserve("+525512345678"))
        assert sorted(first) == [False, True]
        assert not await reserve("525512345678")

    asyncio.run(run())


def test_returning_customer_and_uncertain_welcome_get_no_card(env, outgoing, monkeypatch):  # noqa: F811
    returning = "254700000170"
    uncertain = "254700000171"
    waba = messaging._post_graph

    async def lose_response(url, body):
        if body["to"] == uncertain:
            outgoing.append(("whatsapp", body))
            raise messaging.SendOutcomeUnknown("test timeout")
        return await waba(url, body)

    monkeypatch.setattr(messaging, "_post_graph", lose_response)

    async def run():
        async with env.maker() as db:
            await messaging.save_outbound_message(db, None, returning, "A previous answer", waba_msg_id="wamid.previous")
        assert await runtime._run_and_send(None, returning, "Hello again", hold_line=False)
        assert await runtime._run_and_send(None, uncertain, "Hello", hold_line=False)
        assert [body["type"] for _, body in outgoing] == ["text", "text"]

    asyncio.run(run())


def test_ambiguous_card_send_is_recorded_once(env, outgoing, monkeypatch):  # noqa: F811
    recipient = "254700000172"
    waba = messaging._post_graph

    async def lose_card_response(url, body):
        if body["type"] == "contacts":
            outgoing.append(("whatsapp", body))
            raise messaging.SendOutcomeUnknown("test timeout")
        return await waba(url, body)

    monkeypatch.setattr(messaging, "_post_graph", lose_card_response)

    async def run():
        assert await runtime._run_and_send(None, recipient, "Praise God.", hold_line=False)
        assert await runtime._run_and_send(None, recipient, "What do you sell?", hold_line=False)
        assert [body["type"] for _, body in outgoing] == ["text", "text", "contacts", "text"]
        async with env.maker() as db:
            card = await db.scalar(select(Message).where(
                Message.external_id == recipient, Message.raw_meta["kind"].astext == "contacts"))
            assert card.raw_meta["delivery"]["status"] == "unknown"
            assert card.waba_msg_id is None

    asyncio.run(run())


def test_contact_followup_does_not_hide_the_next_customer_message(env, outgoing, monkeypatch):  # noqa: F811
    from app.services import reply_sweeper

    recipient = "254700000173"
    question = "Can you send a photo of the cassock?"
    send = AsyncMock(return_value=True)
    monkeypatch.setattr(runtime, "_run_and_send", send)
    monkeypatch.setattr(reply_sweeper, "AsyncSessionLocal", env.maker)

    async def run():
        async with env.maker() as db:
            await messaging.save_outbound_message(db, None, recipient, WELCOME, waba_msg_id="wamid.test.first")
            welcome = await db.scalar(select(Message).where(Message.external_id == recipient))
            inbound = Message(conversation_id=welcome.conversation_id, wa_id=recipient, external_id=recipient,
                              direction=MsgDirection.inbound, sender=MsgSender.user, text=question)
            db.add(inbound)
            await db.commit()
            inbound_id = inbound.id

        await welcome_contact.deliver(None, "whatsapp", recipient, NUMBERS, "Praise God.")
        assert [body["type"] for _, body in outgoing] == ["text", "contacts"]
        async with env.maker() as db:
            assert not await runtime._answered_after(db, recipient, "whatsapp", [inbound_id])

        assert await reply_sweeper.sweep_missed_replies(None, min_age_s=0) == 1
        send.assert_awaited_once_with(None, recipient, question, None, hold_line=False)

    asyncio.run(run())


def test_new_year_greeting_is_once_across_real_private_reply_senders(env, outgoing, monkeypatch):  # noqa: F811
    from app.models.conversation import Conversation
    from app.models.person import Identity, Person
    from app.models.user import User
    from app.services import new_year_greeting as seasonal

    phone, psid = "254700000179", "23456789000000179"
    monkeypatch.setattr(seasonal, "active", lambda: True)
    monkeypatch.setattr(runtime, "build_llm", lambda **kw: FakeLLM([{"text": "We have the silver trays."}]))

    async def run():
        async with env.maker() as db:
            customer = Person(display_name="Pastor Moses Example")
            db.add(customer)
            await db.flush()
            for channel, handle in (("whatsapp", phone), ("messenger", psid)):
                db.add(Identity(channel=channel, external_id=handle, person_id=customer.id,
                                confidence="deterministic"))
                db.add(Conversation(channel=channel, external_id=handle, person_id=customer.id,
                                    wa_id=phone if channel == "whatsapp" else None))
            db.add(User(wa_id=phone, name="Pastor Moses Example", person_id=customer.id))
            await db.commit()

        assert await runtime._run_and_send(None, phone, "Do you have silver trays?", hold_line=False)
        assert await runtime._run_and_send_meta(None, "messenger", psid, "What is the price?",
                                                page_id="test-page", hold_line=False)

        async with env.maker() as db:
            outbound = (await db.scalars(select(Message).where(
                Message.external_id.in_([phone, psid]), Message.direction == MsgDirection.outbound
            ))).all()
            greeted = [row for row in outbound if row.text and row.text.startswith("Happy and blessed New Year")]
            assert len(greeted) == 1
            assert greeted[0].text.startswith("Happy and blessed New Year 2027, Pastor Moses!")
            assert "We have the silver trays." in greeted[0].text
            assert any(row.channel == "messenger" and row.text == "We have the silver trays." for row in outbound)

    asyncio.run(run())


def test_new_year_greeting_is_atomic_and_expired_greetings_leave_replies_intact(env, monkeypatch):  # noqa: F811
    from app.models.person import Identity, Person
    from app.services import new_year_greeting as seasonal

    phone, psid = "254700000189", "23456789000000189"
    monkeypatch.setattr(seasonal, "active", lambda: True)
    reply = "The order is ready."
    facts = {"seasonal_greeting": True}

    async def run():
        async with env.maker() as db:
            customer = Person(display_name="Grace Example")
            db.add(customer)
            await db.flush()
            db.add_all([
                Identity(channel="whatsapp", external_id=phone, person_id=customer.id),
                Identity(channel="messenger", external_id=psid, person_id=customer.id),
            ])
            await db.commit()
        assert await seasonal.decorate("whatsapp", phone, "Where is my order?", reply, {}) == reply
        results = await asyncio.gather(
            seasonal.decorate("whatsapp", phone, "Where is my order?", reply, facts),
            seasonal.decorate("messenger", psid, "Where is my order?", reply, facts))
        assert sum(result.startswith("Happy and blessed New Year 2027, Grace!") for result in results) == 1
        assert sum(result == reply for result in results) == 1
        monkeypatch.setattr(seasonal, "active", lambda: False)
        assert await seasonal.decorate("whatsapp", phone, "Where is my order?", reply, facts) == reply

    asyncio.run(run())


def test_established_language_greeting_and_reservation_survive_linked_channels(env, outgoing, monkeypatch):  # noqa: F811
    from app.models.app_setting import AppSetting
    from app.models.conversation import Conversation
    from app.models.person import Identity, Person
    from app.models.user import User
    from app.services import new_year_greeting as seasonal

    phone, psid = "254700000199", "23456789000000199"
    reply = "Mayroon po kaming mga tray."
    monkeypatch.setattr(seasonal, "active", lambda: True)
    monkeypatch.setattr(runtime, "build_llm", lambda **kw: FakeLLM([{"text": reply}]))

    async def run():
        async with env.maker() as db:
            customer = Person(display_name="Maria Example", state={"contact_preferences": {"language": "tl"}})
            db.add(customer)
            await db.flush()
            person_id = customer.id
            for channel, handle in (("whatsapp", phone), ("messenger", psid)):
                db.add(Identity(channel=channel, external_id=handle, person_id=person_id,
                                confidence="deterministic"))
                db.add(Conversation(channel=channel, external_id=handle, person_id=person_id,
                                    wa_id=phone if channel == "whatsapp" else None))
            db.add(User(wa_id=phone, name="Maria Example", person_id=person_id))
            await db.commit()

        assert await runtime._run_and_send_meta(None, "messenger", psid, "Magkano po ang silver tray?",
                                                page_id="test-page", hold_line=False)
        assert await runtime._run_and_send(None, phone, "How much is it?", hold_line=False)

        async with env.maker() as db:
            rows = (await db.scalars(select(Message).where(
                Message.external_id.in_([phone, psid]), Message.direction == MsgDirection.outbound
            ))).all()
            assert sum(row.text == seasonal.greeting("tl", "Maria") + "\n\n" + reply for row in rows) == 1
            assert any(row.channel == "whatsapp" and row.text == reply for row in rows)
            assert await db.get(AppSetting, f"{seasonal._PREFIX}{person_id}") is not None

    asyncio.run(run())


def test_greeting_reservation_survives_later_person_merge(env, monkeypatch):  # noqa: F811
    from app.models.person import Identity, Person
    from app.services import merge, new_year_greeting as seasonal

    phone, psid = "254700000209", "23456789000000209"
    reply, facts = "We have the trays.", {"seasonal_greeting": True}
    monkeypatch.setattr(seasonal, "active", lambda: True)

    async def run():
        async with env.maker() as db:
            primary, secondary = Person(display_name="Grace Example"), Person(display_name="Grace Example")
            db.add_all([primary, secondary])
            await db.flush()
            primary_id, secondary_id = primary.id, secondary.id
            db.add_all([
                Identity(channel="whatsapp", external_id=phone, person_id=primary_id),
                Identity(channel="messenger", external_id=psid, person_id=secondary_id),
            ])
            await db.commit()

        assert (await seasonal.decorate("messenger", psid, "Do you have trays?", reply, facts)).startswith(
            "Happy and blessed New Year 2027, Grace!")
        async with env.maker() as db:
            await merge.merge_persons(db, primary_id, secondary_id)
            await db.commit()
        assert await seasonal.decorate("whatsapp", phone, "Do you have trays?", reply, facts) == reply

    asyncio.run(run())


def test_unknown_language_leaves_greeting_available_after_preference_is_known(env, monkeypatch):  # noqa: F811
    from app.models.app_setting import AppSetting
    from app.models.person import Identity, Person
    from app.services import new_year_greeting as seasonal

    phone = "254700000219"
    reply, facts = "Salamat po.", {"seasonal_greeting": True}
    monkeypatch.setattr(seasonal, "active", lambda: True)
    monkeypatch.setattr(seasonal.customer_state, "note_llm", lambda: None)

    async def run():
        async with env.maker() as db:
            person = Person(display_name="Maria Example")
            db.add(person)
            await db.flush()
            person_id = person.id
            db.add(Identity(channel="whatsapp", external_id=phone, person_id=person_id))
            await db.commit()

        assert await seasonal.decorate("whatsapp", phone, "Nais ko po nito.", reply, facts) == reply
        async with env.maker() as db:
            assert await db.get(AppSetting, f"{seasonal._PREFIX}{person_id}") is None
            person = await db.get(Person, person_id)
            person.state = {"contact_preferences": {"language": "tl"}}
            await db.commit()

        assert await seasonal.decorate("whatsapp", phone, "Magkano po ito?", reply, facts) == (
            seasonal.greeting("tl", "Maria") + "\n\n" + reply)
        assert await seasonal.decorate("whatsapp", phone, "Magkano po ito?", reply, facts) == reply

    asyncio.run(run())


def test_alias_confirmation_once_on_normal_private_replies_and_capture(env, outgoing, monkeypatch):  # noqa: F811
    from app.models.conversation import Conversation
    from app.models.person import Identity, Person
    from app.models.user import User
    from app.services import messaging, name_confirmation, names, new_year_greeting as seasonal

    phone, psid = "254700000229", "23456789000000229"
    reply = "We have the silver trays."
    monkeypatch.setattr(seasonal, "active", lambda: True)
    monkeypatch.setattr(runtime, "build_llm", lambda **kw: FakeLLM([{"text": reply}]))

    async def run():
        async with env.maker() as db:
            state, _ = names.observe({"contact_preferences": {"language": "en"}}, "Spirit", by="whatsapp")
            customer = Person(display_name="Spirit", state=state)
            db.add(customer)
            await db.flush()
            person_id = customer.id
            for channel, handle in (("whatsapp", phone), ("messenger", psid)):
                db.add(Identity(channel=channel, external_id=handle, person_id=person_id,
                                confidence="deterministic", display_name="Spirit"))
                db.add(Conversation(channel=channel, external_id=handle, person_id=person_id,
                                    wa_id=phone if channel == "whatsapp" else None))
            db.add(User(wa_id=phone, name="Spirit", person_id=person_id))
            await db.commit()

        assert await runtime._run_and_send(None, phone, "Do you have silver trays?", hold_line=False)
        assert await runtime._run_and_send_meta(None, "messenger", psid, "What is the price?",
                                                page_id="test-page", hold_line=False)
        async with env.maker() as db:
            rows = (await db.scalars(select(Message).where(Message.person_id == person_id,
                Message.direction == MsgDirection.outbound))).all()
            and_asked = [row.text for row in rows if row.text and name_confirmation._QUESTIONS["en"] in row.text]
            assert len(and_asked) == 1
            assert "Your profile shows “Spirit”." in and_asked[0]
            assert and_asked[0].startswith(seasonal.greeting("en", ""))
            await messaging._record_self_introduction(db, person_id, "My name is Maria Example")
            await db.commit()
        async with env.maker() as db:
            customer = await db.get(Person, person_id)
            assert customer.display_name == "Maria Example"
            assert names.decide(customer.state)["by"] == "stated"
            assert customer.state["name"]["readings"]["whatsapp"]["value"] == "Spirit"
        assert await name_confirmation.decorate("whatsapp", phone, "Hello", reply, {"name_confirmation": True}) == reply

    asyncio.run(run())


def test_alias_question_has_preferred_language_and_is_independent_of_season(env, monkeypatch):  # noqa: F811
    from app.models.person import Identity, Person
    from app.services import name_confirmation, names, new_year_greeting as seasonal

    monkeypatch.setattr(seasonal, "active", lambda: False)
    phone, psid = "254700000239", "23456789000000239"
    reply = "Mayroon po kaming tray."

    async def run():
        async with env.maker() as db:
            state, _ = names.observe({"contact_preferences": {"language": "tl"}}, "Spirit", by="whatsapp")
            customer = Person(display_name="Spirit", state=state)
            db.add(customer)
            await db.flush()
            db.add_all([Identity(channel="whatsapp", external_id=phone, person_id=customer.id),
                        Identity(channel="messenger", external_id=psid, person_id=customer.id)])
            await db.commit()
        assert await name_confirmation.decorate("whatsapp", phone, "Magkano po?", reply, {}) == reply
        facts = {"name_confirmation": True}
        question = "Mayroon po kaming tray. Ilan po ang kailangan ninyo?"
        assert await name_confirmation.decorate("whatsapp", phone, "Magkano po?", question, facts) == question
        wrong_language = "We have this tray and can send it to you tomorrow."
        assert await name_confirmation.decorate("whatsapp", phone, "Magkano po?", wrong_language, facts) == wrong_language
        results = await asyncio.gather(
            name_confirmation.decorate("whatsapp", phone, "Magkano po?", reply, facts),
            name_confirmation.decorate("messenger", psid, "Magkano po?", reply, facts))
        assert results.count(reply) == 1
        assert results.count(reply + "\n\n" + name_confirmation._QUESTIONS["tl"]) == 1
        assert set(seasonal._WORDING) <= set(name_confirmation._QUESTIONS)

    asyncio.run(run())
