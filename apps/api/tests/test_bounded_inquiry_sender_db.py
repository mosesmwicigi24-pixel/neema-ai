"""Replay a complete qualified Messenger enquiry through the real private sender."""
import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy import select

from app.agent import review, runtime
from app.agent.llm import FakeLLM
from app.core.config import settings
from app.models.agent_activity import AgentActivity
from app.models.ai_usage import AiUsage
from app.models.conversation import Conversation, InterceptMode
from app.models.demand_signal import DemandSignal
from app.models.message import Message, MsgDirection, MsgSender
from app.models.person import Identity, Person
from app.services import customer_state, deals, messaging, meta_send, new_year_greeting
from tests.test_bounded_catalog_inquiry import SUBJECT, _fixtures
from tests.test_bounded_inquiry_runtime import QUESTION
from tests.test_calls_db import env, pytestmark  # noqa: F401
from tests.test_security_db import fresh_db  # noqa: F401


@pytest.mark.parametrize("seasonal", [False, True])
def test_live_sender_records_verified_pending_and_sends_one_localized_ack(env, monkeypatch, seasonal):  # noqa: F811
    """The only outbound customer message comes from a durable qualified check."""
    psid, page, provider_id = f"fictional-bounded-psid-{seasonal}", "test-page", f"mid.test.bounds.{seasonal}"
    sent, provider_calls = [], []

    async def transport(path, body, what, page_id=None):
        assert page_id == page
        sent.append(body)
        return {"message_id": provider_id}

    def llm_factory(**kwargs):
        purpose = kwargs.get("purpose")
        llm = FakeLLM([])

        async def complete(**request):
            provider_calls.append(purpose)
            raise AssertionError(f"Unexpected model completion for {purpose}")

        llm.complete = complete
        return llm

    monkeypatch.setattr(runtime, "build_llm", llm_factory)
    reviewer = AsyncMock(side_effect=AssertionError("Unexpected paid reviewer"))
    monkeypatch.setattr(review, "reviewer_verdict", reviewer)
    monkeypatch.setattr(messaging, "catalog_items", AsyncMock(return_value=_fixtures()))
    monkeypatch.setattr(meta_send, "_graph_post", transport)
    monkeypatch.setattr(meta_send, "send_typing_on", AsyncMock())
    outbound_http = AsyncMock(side_effect=AssertionError("Unexpected external HTTP"))
    monkeypatch.setattr(httpx.AsyncClient, "request", outbound_http)
    monkeypatch.setattr(settings, "tier2_bounded_product_context", True)
    monkeypatch.setattr(settings, "official_numbers_by_code", False)
    monkeypatch.setattr(new_year_greeting, "active", lambda: seasonal)
    # Exercise the same state-note switch as a configured production worker,
    # while the fake provider factory prevents every actual completion.
    monkeypatch.setattr(settings, "anthropic_api_key", "fictional-test-key")
    monkeypatch.setattr(settings, "customer_state_note", True)

    async def run():
        async with env.maker() as db:
            person = Person(display_name="Maria Example")
            db.add(person)
            await db.flush()
            conv = Conversation(channel="messenger", external_id=psid, person_id=person.id,
                                intercept_mode=InterceptMode.ai)
            db.add_all([conv, Identity(channel="messenger", external_id=psid,
                                       person_id=person.id, confidence="deterministic")])
            await db.flush()
            inbound = Message(channel="messenger", external_id=psid, person_id=person.id,
                              conversation_id=conv.id, direction=MsgDirection.inbound,
                              sender=MsgSender.user, text=QUESTION, waba_msg_id=f"mid.test.in.{seasonal}")
            db.add(inbound)
            await db.commit()
            person_id, conv_id, inbound_id = person.id, conv.id, str(inbound.id)

        assert await runtime._run_and_send_meta(None, "messenger", psid, QUESTION,
                                                page_id=page, hold_line=False,
                                                inbound_ids=[inbound_id])
        async with env.maker() as db:
            deal = await deals.open_deal_for(db, conversation_id=conv_id)
            assert deals.team_check_open(deal) == SUBJECT
            assert customer_state.language_of(await db.get(Person, person_id)) == "tl"
            events = (await db.scalars(select(AgentActivity).where(
                AgentActivity.conversation_id == conv_id).order_by(AgentActivity.created_at))).all()
            assert [row.tool for row in events if row.tool != "stage"] == [
                "search_catalog", "check_availability"]
            rows = (await db.scalars(select(Message).where(
                Message.conversation_id == conv_id, Message.direction == MsgDirection.outbound
            ).order_by(Message.created_at))).all()
            notes = [row for row in rows if row.media_type == "note"]
            customer = [row for row in rows if row.media_type != "note"]
            assert len(notes) == len(customer) == 1
            assert "Verify delivery" in notes[0].text
            ack = review.pending_check_acknowledgement(QUESTION, "tl")
            assert ack
            expected = (new_year_greeting.greeting("tl", "Maria") + "\n\n"
                        + new_year_greeting.without_opening(ack, "Maria")) if seasonal else ack
            assert customer[0].text == expected and customer[0].waba_msg_id == provider_id
            assert customer[0].sender == MsgSender.ai
            signals = (await db.scalars(select(DemandSignal).where(
                DemandSignal.wa_id == psid, DemandSignal.query == SUBJECT))).all()
            assert len(signals) == 1
            usage = (await db.scalars(select(AiUsage).where(AiUsage.model == "deterministic", AiUsage.wa_id == psid))).all()
            assert len(usage) == 1 and usage[0].prompt_tokens == 0
            assert usage[0].completion_tokens == 0 and usage[0].cost_usd == 0

        assert len(sent) == 1
        assert sent[0]["recipient"] == {"id": psid}
        assert sent[0]["message"]["text"] == expected
        reviewer.assert_not_awaited()
        outbound_http.assert_not_awaited()
        # Includes the post-send state scribe, so a paid call cannot hide
        # behind a zero-token writer/reviewer ledger row.
        assert provider_calls == []

    asyncio.run(run())
