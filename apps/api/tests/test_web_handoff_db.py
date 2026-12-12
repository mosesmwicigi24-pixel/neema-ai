"""Real Postgres plus native WhatsApp ingestion, using synthetic identities."""

import asyncio
import types
from datetime import timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import Response
from sqlalchemy import select

from app.core.config import settings
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.web_handoff import WebHandoff
from app.routers import admin, web_chat
from app.services import wa_native, web_handoff
from tests.test_calls_db import env, pytestmark  # noqa: F401
from tests.test_security_db import fresh_db  # noqa: F401


@pytest.mark.parametrize("short_code", [False, True], ids=["legacy", "short"])
def test_proof_and_cart_are_sender_bound_and_replays_are_idempotent(env, monkeypatch, short_code):
    monkeypatch.setattr(settings, "storefront_key", "synthetic-test-key")
    monkeypatch.setattr(settings, "web_handoff_enabled", True)
    queued = AsyncMock(return_value=None)
    monkeypatch.setattr(wa_native, "_enqueue", queued)
    monkeypatch.setattr(wa_native, "_reply_after_debounce", AsyncMock())
    monkeypatch.setattr(admin, "permissions_of", AsyncMock(return_value={"view_conversations"}))

    suffix = "short" if short_code else "legacy"
    wa_id = "254733000011" if short_code else "254733000001"

    async def issue(session, enquiry, renew=False):
        async with env.maker() as db:
            return await web_chat.prepare_handoff(web_chat.HandoffIn(
                session_id=session, phone=f"+{wa_id}", enquiry=enquiry,
                cart_code="BH-ABCD1234", renew=renew, short_code=short_code,
            ), Response(), db)

    async def deliver(number, mid, token):
        draft = f"Please continue my enquiry.\nCart BH-WXYZ1234.\n{token}"
        await wa_native._ingest_one(
            {"wa_id": number, "wamid": f"{mid}.{suffix}", "type": "text", "text": draft, "agent_text": draft},
            None,
        )

    async def check():
        session = "bhw1-" + ("3" if short_code else "1") * 64
        one = await issue(session, "Can you make a blue cassock?")
        same = await issue(session, "Can you make a blue cassock?")
        assert one == same
        assert one["proof"].startswith("EQ-" if short_code else "BHWEB-")
        async with env.maker() as db:
            row = (await db.execute(select(WebHandoff).where(WebHandoff.reference == one["reference"]))).scalar_one()
            row.expires_at = web_handoff.utc_now() - timedelta(seconds=1)
            await db.commit()

        await deliver(wa_id, "test.expired", one["proof"])
        two = await issue(session, "Can you make a blue cassock?", renew=True)
        assert two["reference"] == one["reference"] and two["proof"] != one["proof"]
        await deliver("256733000001", "test.wrong", two["proof"])
        async with env.maker() as db:
            row = (await db.execute(select(WebHandoff).where(WebHandoff.reference == one["reference"]))).scalar_one()
            assert row.verified_at is None and row.hub_due_at is None

        await asyncio.gather(
            deliver(wa_id, "test.correct", two["proof"]),
            deliver(wa_id, "test.correct", two["proof"]),
        )
        await deliver(wa_id, "test.replay", two["proof"])
        async with env.maker() as db:
            row = (await db.execute(select(WebHandoff).where(WebHandoff.reference == one["reference"]))).scalar_one()
            assert row.verified_wa_id == wa_id and row.verified_message_id == f"test.correct.{suffix}"
            assert bool(row.short_proof_digest) is short_code
            assert row.short_proof_digest != two["proof"]
            assert row.hub_due_at is not None
            source = await db.get(Conversation, row.source_id)
            assert source.person_id is None
            texts = {m.waba_msg_id: m.text for m in (await db.execute(select(Message))).scalars()
                     if m.waba_msg_id and m.waba_msg_id.endswith(f".{suffix}")}
            assert len(texts) == 4
            assert all("BHWEB-" not in t and "EQ-" not in t and "BH-WXYZ1234" not in t for t in texts.values())
            assert [k for k, v in texts.items() if "BH-ABCD1234" in v] == [f"test.correct.{suffix}"]
            wa = (await db.execute(select(Conversation).where(
                Conversation.wa_id == wa_id,
            ))).scalar_one()
            row.hub_customer_id = 177
            await db.commit()
            log = await admin.get_conversation_activity(str(wa.id), db, types.SimpleNamespace())
            event = next(e for e in log["events"] if e["kind"] == "website_handoff")
            assert event["source_conversation_id"] == str(source.id)
            assert event["detail"] == row.reference and "hub_customer_id" not in event
            # The hub's history for customer 177 (never the real hub in a test).
            from app.core import hub_client
            hub_orders = AsyncMock(return_value=[
                {"hub_order_id": 692, "customer_id": 177, "order_number": "BH-1VXJ7IID",
                 "status": "completed", "payment_status": "paid", "total": 4500.0,
                 "currency_code": "KES", "created_at": "2026-12-11T09:30:00+00:00", "items": [{}]},
                {"hub_order_id": 693, "customer_id": 178, "order_number": "BH-OTHER"}])
            monkeypatch.setattr(hub_client, "fetch_customer_orders", hub_orders)
            assert not [e for e in log["events"] if e["kind"] == "order"]
            monkeypatch.setattr(admin, "permissions_of",
                                AsyncMock(return_value={"view_conversations", "view_orders"}))
            allowed = await admin.get_conversation_activity(str(wa.id), db, types.SimpleNamespace())
            linked = next(e for e in allowed["events"] if e["kind"] == "website_handoff")
            assert linked["detail"] == row.reference and linked["hub_customer_id"] == 177
            assert "hub_order_id" not in linked
            hub_orders.assert_awaited_once_with(177)
            placed = [e for e in allowed["events"] if e["kind"] == "order"]
            assert [(e["id"], e["hub_order_id"], e["hub_order_number"]) for e in placed] == [
                ("hub-ord-692", 692, "BH-1VXJ7IID")]
            assert "BH-OTHER" not in str(allowed)
            assert "cassock" not in str(log) and two["proof"] not in str(log)

        assert not any("BHWEB-" in str(c) or "EQ-" in str(c) or "BH-WXYZ1234" in str(c)
                       for c in queued.await_args_list)
        done = await issue(session, "Can you make a blue cassock?")
        assert done == {"reference": one["reference"], "status": "linked"}
        new = await issue(session, "Can you make a white cope?")
        assert new["reference"] != one["reference"] and new["status"] == "pending"

    asyncio.run(check())


def test_short_code_collision_preserves_existing_proofs(env, monkeypatch):
    monkeypatch.setattr(settings, "storefront_key", "synthetic-test-key")
    original = web_handoff._short_proof

    async def check():
        async with env.maker() as db:
            first_source = Conversation(wa_id="web_collision_first")
            second_source = Conversation(wa_id="web_collision_second")
            db.add_all([first_source, second_source])
            await db.flush()
            first = await web_handoff.prepare(db, first_source.id, "+254733000004",
                                               "First", None, renew=False, short_code=True)
            legacy = await web_handoff.prepare(db, second_source.id, "+254733000005",
                                                "Second", None, renew=False)
            await db.commit()

            def with_collision(row, attempt):
                if row.source_id == second_source.id and attempt == 0:
                    return first["proof"]
                return original(row, attempt)

            monkeypatch.setattr(web_handoff, "_short_proof", with_collision)
            second = await web_handoff.prepare(db, second_source.id, "+254733000005",
                                                "Second", None, renew=False, short_code=True)
            same = await web_handoff.prepare(db, second_source.id, "+254733000005",
                                              "Second", None, renew=False, short_code=True)
            assert second == same
            assert second["proof"] != first["proof"]
            assert second["reference"] == legacy["reference"]

            legacy_row = await web_handoff.redeem(db, legacy["proof"], "254733000005", "test.old")
            assert legacy_row.reference == second["reference"]
            assert await web_handoff.redeem(db, second["proof"], "254733000005", "test.old") == legacy_row
            assert await web_handoff.redeem(db, second["proof"], "254733000005", "test.later") is None

            first_row = await web_handoff.redeem(db, first["proof"], "254733000004", "test.first")
            assert first_row.reference == first["reference"]
            await db.commit()

    asyncio.run(check())


def test_short_code_parser_handles_forwarded_and_malformed_codes():
    code = "EQ-K4M7-R9DX-2Q6H"
    assert web_handoff.strip_proofs(f"Hello.\n{code.lower()} {code}") == ("Hello.", code)
    assert web_handoff.strip_proofs(f"Hello. {code} EQ-X1C2-Q44H-6TDV") == ("Hello.", None)
    assert web_handoff.strip_proofs("Hello. EQ-not-valid") == ("Hello.", None)


def test_hub_outage_retries_with_same_reference_and_no_transcript(env, monkeypatch):
    monkeypatch.setattr(settings, "storefront_key", "synthetic-test-key")
    monkeypatch.setattr(settings, "hub_storefront_key", "synthetic-hub-key")
    monkeypatch.setattr(settings, "hub_api_token", "synthetic-account-reader")
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.test")
    posted = []
    lookups = []

    def send(request):
        import json
        if request.method == "GET":
            assert request.url.params["phone"] == "+254733000002"
            lookups.append(request)
            return httpx.Response(200, json={"customers": [{"id": 740}]})
        posted.append(json.loads(request.content))
        if len(posted) == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"lead": {"id": 12}})

    async def check():
        async with env.maker() as db:
            issued = await web_handoff.prepare(
                db, (await new_conversation(db)).id, "+254733000002",
                "My private question", None, renew=False,
            )
            assert await web_handoff.redeem(db, issued["proof"], "254733000002", "test.hub")
            await db.commit()
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
            async with env.maker() as db:
                # The prior test may have left a queued example in this module DB.
                rows = (await db.execute(select(WebHandoff))).scalars().all()
                for r in rows:
                    if r.reference != issued["reference"]:
                        r.hub_due_at = None
                await db.commit()
                assert await web_handoff.sync_one(db, client)
                row = next(r for r in rows if r.reference == issued["reference"])
                assert row.hub_lead_id is None and row.hub_due_at > web_handoff.utc_now()
                row.hub_due_at = web_handoff.utc_now()
                await db.commit()
            async with env.maker() as db:
                assert await web_handoff.sync_one(db, client)
                assert not await web_handoff.sync_one(db, client)
                row = (await db.execute(select(WebHandoff).where(
                    WebHandoff.reference == issued["reference"],
                ))).scalar_one()
                assert row.hub_lead_id == 12 and row.hub_due_at is None
                assert row.hub_customer_id == 740 and row.hub_identity_status == "matched"
        assert len(lookups) == 1
        assert posted[0] == posted[1]
        assert posted[0]["client_request_id"] == issued["reference"]
        assert "My private question" not in str(posted)

    async def new_conversation(db):
        row = Conversation(wa_id="web_test_hub_retry")
        db.add(row)
        await db.flush()
        return row

    asyncio.run(check())


def test_shared_hub_number_requires_review(monkeypatch):
    monkeypatch.setattr(settings, "hub_api_url", "https://hub.example.test")

    async def check():
        row = types.SimpleNamespace(expected_phone="+254733000003", hub_customer_id=None)
        def send(request):
            return httpx.Response(200, json={"customers": [{"id": 740}, {"id": 741}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as client:
            await web_handoff._resolve_hub_customer(row, client)
        assert row.hub_identity_status == "ambiguous" and row.hub_customer_id is None

    asyncio.run(check())
