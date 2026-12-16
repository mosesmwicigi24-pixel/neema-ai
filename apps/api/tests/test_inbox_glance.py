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


def test_purchase_history_projects_only_paid_orders_after_verified_lookup():
    record = {"orders": [
        {"order_number": "paid-kes", "payment_status": "paid", "currency_code": "KES", "total": 500},
        {"order_number": "paid-usd", "payment_status": "settled", "currency_code": "USD", "total": 12},
        {"order_number": "deposit", "payment_status": "partial", "currency_code": "KES", "total": 200},
        {"order_number": "refunded", "payment_status": "paid", "status": "refunded", "total": 23},
    ]}
    evidence = {"source": "hub", "status": "ok", "complete_lookup": True, "unverified_numbers": 0}
    profile = {**record, "purchase_history": evidence}
    result = crm._glance(profile, purchases=True)
    assert [(row["number"], row["amount"], row["currency"]) for row in result["purchases"]] == [
        ("paid-kes", 500, "KES"), ("paid-usd", 12, "USD")
    ]
    for patch in ({"partial": True}, {"unverified_numbers": 1}, {"truncated": True}):
        assert crm._glance({**profile, "purchase_history": {**evidence, **patch}}, purchases=True)["purchases"] is None
    assert crm._glance({"purchase_history": {**evidence, "status": "none"}}, purchases=True)["purchases"] == []
