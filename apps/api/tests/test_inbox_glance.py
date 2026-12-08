import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.main  # noqa: F401
from app.routers import crm


def test_glance_contains_only_complete_history_and_keeps_currency_groups():
    money = [{"currency": "USD", "amount": 220, "orders": 1}, {"currency": "KES", "amount": 300, "orders": 0}]
    history = dict(status="ok", source="hub", complete_lookup=True, collected=money, unverified_numbers=0)
    profile = dict(lead_score=68, name="private", purchase_history=history)
    assert crm._glance(profile) == {"lead_score": 68, "collected": money}
    for patch in [dict(status="unavailable"), dict(unverified_numbers=1), dict(partial=True), dict(complete_lookup=False),
                  dict(truncated=True), dict(source="neema_only")]:
        assert not crm._glance(dict(profile, purchase_history={**history, **patch}))["collected"]


def test_glance_does_not_create_missing_users_or_follow_a_different_person(monkeypatch):
    async def allowed(*args):
        return {"view_conversations", "view_orders"}

    async def thread(*args):
        return SimpleNamespace(person_id="right", channel="messenger", external_id="handle")

    async def lookup(*args, create):
        assert create is False
        return SimpleNamespace(person_id="wrong")

    monkeypatch.setattr("app.core.permissions.permissions_of", allowed)
    monkeypatch.setattr(crm, "_resolve_customer_user", lookup)
    assert asyncio.run(crm.conversation_glance(None, None, SimpleNamespace(get=thread), None)) is None


@pytest.mark.parametrize("permissions", [set(), {"view_conversations"}, {"view_orders"}])
def test_glance_checks_access_before_read(monkeypatch, permissions):
    async def effective(*args):
        return permissions

    monkeypatch.setattr("app.core.permissions.permissions_of", effective)
    with pytest.raises(HTTPException) as e:
        asyncio.run(crm.conversation_glance(None, None, None, None))
    assert e.value.status_code == 403
