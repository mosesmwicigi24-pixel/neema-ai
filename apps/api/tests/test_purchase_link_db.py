"""Fictional buyers through the same event, identity and CRM entry points."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text

from app.models.agent import Agent
from app.models.message import Message
from app.models.order_event import OrderEvent
from app.models.person import Person, PersonMerge
from app.models.user import User
from app.routers import crm
from app.services import hub_events, identity, purchase_history, reported_contact
from app.services.channel import get_or_create_conversation
from tests import test_calls_db as calls, test_security_db as security

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = calls.pytestmark


def test_purchase_link_and_undo(env, world, monkeypatch):
    async def no_hub(*args, **kwargs):
        return {"status": "unavailable", "orders": []}

    monkeypatch.setattr(purchase_history, "read", no_hub)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=None)))

    async def run():
        async with env.maker() as db:
            agent = await db.get(Agent, UUID(world["boss"]))
            viewer = await db.get(Agent, UUID(world["ann"]))
            different_page = await identity.resolve_or_create_person(db, "messenger", "990000000000009983",
                                                                    raw_profile={"page_id": "fixture-page-one"})
            other_page = await identity.resolve_or_create_person(db, "facebook", "990000000000009983",
                                                                raw_profile={"page_id": "fixture-page-two"})
            assert different_page.person_id != other_page.person_id
            for idx, number in enumerate(("+12025550143", "+254722123456", "+12025550161")):
                handle = f"99000000000000990{idx}"
                social = await identity.resolve_or_create_person(db, "messenger", handle,
                                                                raw_profile={"page_id": "fixture"})
                source = social.person_id
                facebook = await identity.resolve_or_create_person(db, "facebook", handle,
                                                                   raw_profile={"page_id": "fixture"})
                assert facebook.person_id == source
                conv = await get_or_create_conversation(db, "messenger", handle, person_id=source)
                message = Message(channel="messenger", external_id=handle, person_id=source,
                                  conversation_id=conv.id, direction="inbound", sender="user", text="hello")
                db.add(message)
                person = await db.get(Person, source)
                person.state = {"contact_details": {"email": "fixture@example.invalid"},
                                "profile": {"role": "Pastor"}}
                if idx == 1:
                    from app.services import geography
                    person.state, _ = geography.observe(person.state, "probable_country", "KE",
                                                        by="stated", confidence="high")
                db.add(User(wa_id=handle, person_id=source, phone=number))
                order = OrderEvent(id=f"fixture-purchase-{idx}", wa_id=number[1:], person_id=source,
                                   channel="messenger", hub_order_id=9001 + idx,
                                   hub_order_number=f"TEST-{idx}", hub_push_status="pushed",
                                   hub_total=100, subtotal=100, state={"checkout": {
                                       "client_request_id": f"fixture-{idx}", "buyer": {"phone": number[1:]}}})
                db.add(order)
                await db.commit()
                wa = None
                if idx != 2:
                    wa = await identity.resolve_or_create_person(db, "whatsapp", number[1:],
                                                                  source="whatsapp_inbound")
                    db.add(User(wa_id=number[1:], person_id=wa.person_id, phone=number))
                    await db.commit()
                async def shared():
                    shared_number = "0722123456" if idx == 1 else number
                    await reported_contact.record(db, source, text=f"My phone is {shared_number}",
                                                  channel="messenger", at=datetime.now(timezone.utc))
                    await db.commit()
                if idx != 1:
                    await shared()
                if idx == 0:
                    from app.services.reconcile import reconcile_payment
                    payer = await reconcile_payment(db, payer_msisdn="+12025550191", hub_order_id=order.hub_order_id)
                    assert payer["resolved"] and payer["order_events_stamped"] == 0
                    await db.commit()
                    await db.refresh(order)
                    assert order.person_id == source
                    synthetic = {"id": "mpesa:FICTIONAL", "type": "order.paid",
                                 "hub_order_id": order.hub_order_id, "order_number": order.hub_order_number,
                                 "customer_phone": number}
                    applied = await hub_events.apply_order_state(db, synthetic)
                    await hub_events.settle_paid(db, synthetic, applied["match"], applied["order"])
                    assert social.person_id == source
                event = {"id": f"fixture-paid-{idx}", "type": "order.paid", "hub_order_id": order.hub_order_id,
                         "order_number": order.hub_order_number, "payment_status": "partial"}
                result = await hub_events.apply_order_state(db, event)
                await hub_events.settle_paid(db, event, result["match"], result["order"])
                assert social.person_id == source
                event.update(type="order.paid", payment_status="paid")
                result = await hub_events.apply_order_state(db, event)
                await hub_events.settle_paid(db, event, result["match"], result["order"])
                if idx == 1:
                    assert social.person_id == source
                    await shared()
                if idx == 2:
                    assert (await db.get(Person, source)).state["purchase_link"]["status"] == "awaiting_whatsapp"
                    wa = await identity.resolve_or_create_person(db, "whatsapp", number[1:], source="whatsapp_inbound")
                    db.add(User(wa_id=number[1:], person_id=wa.person_id, phone=number))
                    await db.commit()
                await db.refresh(social)
                assert social.person_id == wa.person_id
                await db.refresh(message)
                await db.refresh(order)
                assert message.person_id == order.person_id == wa.person_id
                profile = await crm.get_customer(handle, request, db, agent, "messenger")
                assert profile["email"] == "fixture@example.invalid"
                assert profile["role"] == "Pastor"
                assert profile["purchase_links"][0]["order"] == order.hub_order_number
                assert profile["total_orders"] == 1
                from_uuid = await crm.get_customer(str((await db.scalar(select(User).where(User.wa_id == handle))).id),
                                                  request, db, agent)
                assert from_uuid["id"] == profile["id"]
                audit = await db.scalar(select(PersonMerge).where(PersonMerge.secondary_person_id == source))
                assert audit is not None
                if idx == 0:
                    with pytest.raises(HTTPException) as forbidden:
                        await crm.unmerge_customer(handle, {"merge_id": str(audit.id)}, db, viewer, "messenger")
                    assert forbidden.value.status_code == 403
                    await db.execute(text("UPDATE agents SET custom_permissions = '[\"view_crm\"]' WHERE id = :id"),
                                     {"id": viewer.id})
                    await db.commit()
                    hidden = await crm.get_customer(handle, request, db, viewer, "messenger")
                    assert "purchase_links" not in hidden and not hidden["can_undo_purchase_link"]
                await crm.unmerge_customer(handle, {"merge_id": str(audit.id)}, db, agent, "messenger")
                await db.refresh(social)
                await db.refresh(message)
                await db.refresh(order)
                assert social.person_id == message.person_id == order.person_id == source
                result = await hub_events.apply_order_state(db, event)
                await hub_events.settle_paid(db, event, result["match"], result["order"])
                await db.refresh(social)
                assert social.person_id == source
    asyncio.run(run())


def test_staff_purchase_link_and_conflicting_claims(env, world):
    from app.services import purchase_link
    from app.services.payment_picker import fingerprint

    async def run():
        async with env.maker() as db:
            phone = "+12025550171"
            social = await identity.resolve_or_create_person(db, "messenger", "990000000000009991")
            original = social.person_id
            conv = await get_or_create_conversation(db, "messenger", social.external_id, person_id=original)
            claim = Message(channel="messenger", external_id=social.external_id, conversation_id=conv.id,
                            person_id=original, direction="inbound", sender="user", text="I paid", raw_meta={
                                "staff_payment_link": {"picker": True, "by": world["ann"], "id": 9099,
                                                       "number": "FIXTURE-9099", "person": str(original),
                                                       "phone_key": fingerprint(phone)}})
            db.add(claim)
            await reported_contact.record(db, original, text=f"My phone is {phone}", channel="messenger",
                                          at=datetime.now(timezone.utc))
            await db.commit()
            whatsapp = await identity.resolve_or_create_person(db, "whatsapp", phone[1:], source="whatsapp_inbound")
            await db.commit()
            assert social.person_id != whatsapp.person_id
            competing = await identity.resolve_or_create_person(db, "messenger", "990000000000009992")
            await reported_contact.record(db, competing.person_id, text=f"My phone is {phone}", channel="messenger",
                                          at=datetime.now(timezone.utc))
            await db.commit()
            event = {"hub_order_id": 9099, "order_number": "FIXTURE-9099", "payment_status": "paid",
                     "customer_phone": phone}
            await purchase_link.on_hub_staff_payment(db, event)
            await db.commit()
            assert social.person_id == original
            assert (await db.get(Person, original)).state["purchase_link"]["status"] == "review"
            await reported_contact.record(db, competing.person_id, text="My phone is +12025550172",
                                          channel="messenger", at=datetime.now(timezone.utc))
            await db.commit()
            await purchase_link.on_hub_staff_payment(db, event)
            await db.commit()
            await db.refresh(social)
            await db.refresh(claim)
            assert social.person_id == whatsapp.person_id
            assert claim.raw_meta["staff_payment_link"]["person"] == str(whatsapp.person_id)
            audit = await db.scalar(select(PersonMerge).where(PersonMerge.secondary_person_id == original))
            from app.services.merge import unmerge
            await unmerge(db, audit)
            await db.commit()
            await db.refresh(claim)
            assert claim.person_id == original
            assert claim.raw_meta["staff_payment_link"]["person"] == str(original)
    asyncio.run(run())


def test_concurrent_paid_events_create_one_audit(env, world):
    from app.services import purchase_link

    async def run():
        phone = "+12025550183"
        async with env.maker() as db:
            social = await identity.resolve_or_create_person(db, "messenger", "990000000000009993")
            source = social.person_id
            wa = await identity.resolve_or_create_person(db, "whatsapp", phone[1:], source="whatsapp_inbound")
            target = wa.person_id
            await reported_contact.record(db, source, text=f"My phone is {phone}", channel="messenger",
                                          at=datetime.now(timezone.utc))
            order = OrderEvent(id="fixture-purchase-concurrent", wa_id=phone[1:], person_id=source,
                               channel="messenger", hub_order_id=9199, hub_order_number="FIXTURE-9199",
                               hub_push_status="pushed", hub_payment_status="paid", subtotal=100,
                               state={"checkout": {"client_request_id": "fixture-race", "buyer": {"phone": phone}}})
            db.add(order)
            await db.commit()

        async def deliver(number):
            async with env.maker() as db:
                order = await db.get(OrderEvent, "fixture-purchase-concurrent")
                await purchase_link.on_paid(db, order, {"id": f"paid-race-{number}", "customer_phone": phone})
                await db.commit()

        await asyncio.gather(deliver(1), deliver(2))
        async with env.maker() as db:
            audits = (await db.scalars(select(PersonMerge).where(PersonMerge.secondary_person_id == source))).all()
            assert len(audits) == 1 and audits[0].primary_person_id == target
            order = await db.get(OrderEvent, "fixture-purchase-concurrent")
            assert order.person_id == target
    asyncio.run(run())
