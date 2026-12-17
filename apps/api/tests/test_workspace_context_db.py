"""Scoped staff history and explicit checkout attribution on isolated Postgres."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import select, text

from app.models.agent_activity import AgentActivity
from app.models.call import Call
from app.models.checkout_attempt import CheckoutAttempt
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.person import Identity, Person
from app.models.product_record import CheckoutQuoteLink, CustomerQuote
from app.routers import crm, product_records
from app.services.quote_followup import QUOTE_META
from tests import test_calls_db as calls, test_security_db as security

fresh_db, world, env = security.fresh_db, calls.world, calls.env
pytestmark = calls.pytestmark


def test_staff_history_requires_permissions_and_a_current_identity(env, world, monkeypatch):
    env.client.app.include_router(crm.router, prefix="/api/admin")
    roles = {
        world["ann"]: {"view_conversations", "view_orders", "add_notes"},
        world["ben"]: {"view_conversations", "view_orders"},
        world["boss"]: {"view_orders"},
    }

    async def permissions(db, agent):
        return roles[str(agent.id)]

    monkeypatch.setattr("app.core.permissions.permissions_of", permissions)

    async def seed():
        async with env.maker() as db:
            person, other = Person(display_name="Fixture"), Person(display_name="Fixture")
            db.add_all([person, other])
            await db.flush()
            current = Conversation(channel="whatsapp", wa_id="12025550164", person_id=person.id)
            sibling = Conversation(channel="messenger", external_id="linked-commitment", person_id=person.id)
            unlinked = Conversation(channel="messenger", external_id="old-handle", person_id=person.id)
            db.add_all([current, sibling, unlinked,
                        Identity(channel="whatsapp", external_id=current.wa_id, person_id=person.id),
                        Identity(channel="messenger", external_id=sibling.external_id, person_id=person.id)])
            await db.flush()
            at = datetime(2026, 10, 1, tzinfo=timezone.utc)
            for conversation, actor_person, label in [
                (sibling, person.id, "Check delivery date"),
                (sibling, other.id, "Wrong owner"),
                (unlinked, person.id, "Unlinked handle"),
            ]:
                db.add(AgentActivity(conversation_id=conversation.id, person_id=actor_person,
                    channel=conversation.channel, tool="commitment", summary=label, created_at=at))
            for key, reviewed in [("reviewed", at), ("unreviewed", None)]:
                db.add(Call(call_id=f"commitment-{key}", channel="whatsapp", wa_id=current.wa_id,
                            person_id=person.id, status="completed", started_at=at - timedelta(days=1),
                            reviewed_at=reviewed, insights={"commitments": [f"{key} detail"]}))
            await db.commit()
            return current.id

    conversation_id = asyncio.run(seed())
    path = f"/api/admin/conversations/{conversation_id}/commitment-history"
    assert env.client.get(path, headers=security._as(world["boss"])).status_code == 403
    allowed = env.client.get(path, headers=security._as(world["ann"]))
    assert allowed.status_code == 200, allowed.text
    assert [(item["source"], item["detail"]) for item in allowed.json()["items"]] == [
        ("activity", ""), ("reviewed_call", "reviewed detail"),
    ]
    limited = env.client.get(path, headers=security._as(world["ben"])).json()["items"]
    assert [item["label"] for item in limited] == ["Check delivery date"]


def test_explicit_quote_links_require_same_reply_and_checkout_terms(env, world):
    env.client.app.include_router(product_records.router, prefix="/api/admin")

    async def seed():
        async with env.maker() as db:
            person = Person(display_name="Quote fixture")
            db.add(person)
            await db.flush()
            phone = "12025550164"
            conversation = Conversation(channel="whatsapp", wa_id=phone, person_id=person.id)
            db.add(conversation)
            await db.flush()
            date = datetime(2026, 10, 1, tzinfo=timezone.utc)
            lines = [
                {"product_id": 4, "variant_id": 41, "sku": "SKU-41", "quantity": 1, "currency": "KES", "price": 4500},
                {"product_id": 5, "variant_id": 51, "sku": "SKU-51", "quantity": 2, "currency": "KES", "price": 900},
            ]
            fields = {"wa_id": phone, "channel": "whatsapp", "person_id": person.id,
                      "conversation_id": conversation.id}
            source = Message(**fields, direction="outbound", sender="ai", waba_msg_id="fixture-outbound",
                             text="Here is the quote", created_at=date, raw_meta={QUOTE_META: lines})
            db.add(source)
            await db.flush()
            reply = Message(**fields, direction="inbound", sender="user", reply_to_id=source.id,
                            text="I accept this quote", created_at=date + timedelta(minutes=1))
            unrelated = Message(**fields, direction="inbound", sender="user",
                                text="Thank you", created_at=reply.created_at)
            checkout = CheckoutAttempt(client_request_id="quote-link-fixture", channel="whatsapp",
                store_key=phone, person_id=person.id, fingerprint="fixture", state="placed",
                hub_order_id=654, hub_order_number="TEST-654", accepted_currency="KES",
                created_at=date + timedelta(minutes=2), request={"quote_prices": True, "accepted_lines": [
                    {"product_id": row["product_id"], "variant_id": row["variant_id"],
                     "quantity": row["quantity"], "unit_price": str(row["price"])} for row in lines
                ]})
            quotes = [CustomerQuote(owner=f"whatsapp:{phone}", product_name=row["sku"],
                hub_product_id=str(row["product_id"]), variant_sku=row["sku"], quantity=row["quantity"],
                amount=row["price"], currency="KES", message_id=source.waba_msg_id, issued_at=date) for row in lines]
            db.add_all([reply, unrelated, checkout, *quotes])
            for agent, grants in (("ben", '["view_conversations","view_orders"]'),
                                  ("ann", '["manage_orders"]')):
                await db.execute(text("UPDATE agents SET custom_permissions = CAST(:grants AS jsonb) WHERE id = :id"),
                                 {"grants": grants, "id": UUID(world[agent])})
            await db.commit()
            return checkout.id, reply.id, unrelated.id, [quote.id for quote in quotes]

    checkout, accepted, unrelated, quotes = asyncio.run(seed())
    path = "/api/admin/records/quotes/checkout-links"
    body = {"checkout_attempt_id": str(checkout), "acceptance_message_id": str(accepted),
            "quote_ids": list(map(str, quotes))}
    boss = security._as(world["boss"])
    assert env.client.post(path, headers=security._as(world["ben"]), json=body).status_code == 403
    assert env.client.post(path, headers=security._as(world["ann"]), json=body).status_code == 403
    assert env.client.post(path, headers=boss, json={**body, "acceptance_message_id": str(unrelated)}).status_code == 409
    assert env.client.post(path, headers=boss, json={**body, "quote_ids": body["quote_ids"][:1]}).status_code == 409
    for _ in range(2):
        response = env.client.post(path, headers=boss, json=body)
        assert response.status_code == 200, response.text

    async def stored():
        async with env.maker() as db:
            links = (await db.scalars(select(CheckoutQuoteLink).where(
                CheckoutQuoteLink.checkout_attempt_id == checkout,
            ))).all()
            assert len(links) == 2
            assert {link.quote_id for link in links} == set(quotes)
            assert all(link.acceptance_message_id == accepted
                       and link.linked_by_agent_id == UUID(world["boss"]) for link in links)
            attempt = await db.get(CheckoutAttempt, checkout)
            assert attempt.state == "placed" and attempt.hub_order_number == "TEST-654"
    asyncio.run(stored())


def test_checkout_attention_is_read_only_scoped_and_paginated(env, world, monkeypatch):
    at = datetime(2026, 10, 10, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.checkout.now", lambda: at)
    old = at - timedelta(minutes=5)

    async def seed():
        async with env.maker() as db:
            buyer, other = Person(display_name="Checkout buyer"), Person(display_name="Do not show")
            db.add_all([buyer, other])
            await db.flush()
            chat = Conversation(channel="messenger", external_id="checkout-buyer", person_id=buyer.id)
            wrong = Conversation(channel="messenger", external_id="mismatched-person", person_id=other.id)
            db.add_all([chat, wrong])
            await db.flush()

            def attempt(key, state="pending", when=old, **fields):
                values = {"person_id": buyer.id, "tries": 2, "created_at": when, "updated_at": when, **fields}
                return CheckoutAttempt(channel="messenger", store_key=key, state=state,
                    client_request_id=f"queue-{key}", fingerprint="fixture", **values)

            stalled = attempt(chat.external_id, last_error="raw provider error", buyer_phone="private fixture")
            refused = attempt(wrong.external_id, "refused")
            replaced = attempt("replaced", "superseded")
            missing_id = attempt("missing", "placed")
            db.add_all([
                stalled, refused, replaced, missing_id,
                attempt("active", lease_until=at + timedelta(seconds=30)),
                attempt("recent", when=at),
                attempt("confirmed", state="placed", hub_order_id=672),
            ])
            await db.execute(text("""UPDATE agents SET custom_permissions='["view_orders","view_conversations"]'
                                      WHERE id=:id"""), {"id": UUID(world["ben"])})
            await db.commit()
            return chat.id, stalled.id, refused.id, replaced.id, missing_id.id

    chat, stalled, refused, replaced, missing_id = asyncio.run(seed())
    path = "/api/admin/orders/checkout-attention"
    boss = security._as(world["boss"])
    assert env.client.get(path, headers=security._as(world["ben"])).status_code == 403
    assert env.client.get(path, params={"cursor": "malformed"}, headers=boss).status_code == 400
    first = env.client.get(path, params={"limit": 2}, headers=boss).json()
    second = env.client.get(path, params={"limit": 2, "cursor": first["next_cursor"]}, headers=boss).json()
    assert len(first["items"]) == len(second["items"]) == 2 and second["next_cursor"] is None
    rows = {row["id"]: row for row in first["items"] + second["items"]}
    assert rows.keys() == {str(stalled), str(refused), str(replaced), str(missing_id)}
    assert rows[str(stalled)] == {
        "id": str(stalled), "channel": "messenger", "state": "pending", "tries": 2,
        "created_at": old.isoformat(), "updated_at": old.isoformat(),
        "conversation_id": str(chat), "name": "Checkout buyer",
    }
    assert rows[str(refused)]["conversation_id"] is None and rows[str(refused)]["name"] is None

    async def verify_and_resolve():
        async with env.maker() as db:
            row = await db.get(CheckoutAttempt, stalled)
            assert row.state == "pending" and row.tries == 2 and row.hub_order_id is None
            assert row.last_error == "raw provider error"
            row.state = "placed"
            row.hub_order_id = 673
            await db.commit()

    asyncio.run(verify_and_resolve())
    assert str(stalled) not in {row["id"] for row in env.client.get(path, headers=boss).json()["items"]}
