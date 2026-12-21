from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent import runtime
from app.models.conversation import InterceptMode
from app.routers import admin
from app.services import conversation


@pytest.fixture
def scenario(monkeypatch):
    agent = SimpleNamespace(id=uuid4(), name="Demo agent")
    chat = SimpleNamespace(id=uuid4(), wa_id="12025550163", external_id="12025550163",
                           channel="whatsapp", intercept_mode=InterceptMode.human,
                           assigned_agent_id=agent.id)
    message = SimpleNamespace(text="I'd like two shirts.", direction="inbound", media_type=None)
    db = SimpleNamespace(
        execute=AsyncMock(side_effect=[
            Mock(scalar_one_or_none=Mock(return_value=chat)),
            Mock(scalars=Mock(return_value=Mock(all=Mock(return_value=[message])))),
        ]),
        get=AsyncMock(return_value=SimpleNamespace(name="Another agent")),
    )
    turn = AsyncMock(return_value="Thank you! Which city would you like delivery to?")
    remember = AsyncMock()
    permissions = AsyncMock(return_value={"view_conversations", "reply_conversations"})
    monkeypatch.setattr(admin, "permissions_of", permissions)
    monkeypatch.setattr(runtime, "build_llm", Mock(return_value=object()))
    monkeypatch.setattr(runtime, "run_turn", turn)
    monkeypatch.setattr(conversation, "remember_draft", remember)

    test_app = FastAPI()
    test_app.include_router(admin.router)
    test_app.state.redis = None
    test_app.dependency_overrides[admin.get_current_agent] = lambda: agent
    test_app.dependency_overrides[admin.get_db] = lambda: db
    return SimpleNamespace(
        client=TestClient(test_app), path=f"/conversations/{chat.id}/generate-draft",
        chat=chat, turn=turn, remember=remember, permissions=permissions,
    )


def test_guided_draft_uses_notes_as_staff_context_only(scenario):
    notes = "Quote the two shirts, add payment details and ask for the city."
    result = scenario.client.post(scenario.path, json={"key_points": notes})
    assert result.status_code == 200
    assert result.json() == {"draft": scenario.turn.return_value}
    kwargs = scenario.turn.await_args.kwargs
    assert kwargs["user_text"] == "I'd like two shirts."
    assert kwargs["read_only"] is True
    assert notes in kwargs["extra_note"]
    assert "verified price and currency" in kwargs["extra_note"]
    scenario.remember.assert_not_awaited()


def test_existing_draft_keeps_the_shared_approval_path(scenario):
    result = scenario.client.post(scenario.path, json={})
    assert result.status_code == 200
    assert "extra_note" not in scenario.turn.await_args.kwargs
    scenario.remember.assert_awaited_once_with(None, scenario.chat.id, scenario.turn.return_value)


@pytest.mark.parametrize("points", ["  ", "x" * 1201, 123])
def test_invalid_points_never_reach_the_model(scenario, points):
    result = scenario.client.post(scenario.path, json={"key_points": points})
    assert result.status_code == 422
    scenario.turn.assert_not_awaited()


@pytest.mark.parametrize("state, expected", [("view_only", 403), ("ai", 409), ("other_agent", 409)])
def test_drafting_requires_reply_access_and_a_staff_held_chat(scenario, state, expected):
    if state == "view_only":
        scenario.permissions.return_value = {"view_conversations"}
    elif state == "ai":
        scenario.chat.intercept_mode = InterceptMode.ai
    else:
        scenario.chat.assigned_agent_id = uuid4()
    result = scenario.client.post(scenario.path, json={"key_points": "Ask for their city."})
    assert result.status_code == expected
    scenario.turn.assert_not_awaited()


def test_comment_keeps_public_channel_rules(scenario):
    scenario.chat.channel = "facebook"
    result = scenario.client.post(scenario.path, json={"key_points": "Quote and ask for their city."})
    assert result.status_code == 200
    assert scenario.turn.await_args.kwargs["public_comment"] is True


def test_model_failure_leaves_the_shared_draft_alone(scenario):
    scenario.turn.side_effect = RuntimeError("fixture model error")
    result = scenario.client.post(scenario.path, json={"key_points": "Ask for their city."})
    assert result.status_code == 502
    assert result.json() == {"detail": "Neema could not generate a draft"}
    scenario.remember.assert_not_awaited()
