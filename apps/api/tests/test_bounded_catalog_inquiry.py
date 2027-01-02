"""Fictional catalogue and conversation evidence for the qualified single-item lane."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import app.main  # noqa: F401
from app.agent import tools
from app.services import deals, demand
from app.models.conversation import InterceptMode


SUBJECT = "wooden communion set double with cup"


def _product(product_id, name, price, **kwargs):
    return {"hub_product_id": product_id, "name": name, "sku": f"T{product_id}",
            "slug": f"fictional-{product_id}", "category": "Holy Communion",
            "price": price * 100, "price_usd": price, **kwargs}


def _fixtures():
    return [_product(1, "Small Wooden Communion Tray (50 cups)", 30),
            _product(2, "Wooden tray", 50),
            _product(3, "Double silver communion set", 170),
            _product(4, "Wooden communion set single with cup", 90),
            _product(5, "Communion cups (50)", 10),
            _product(6, "Unrelated wooden item", 60),
            _product(7, "Chalice set", 115),
            _product(8, "Wooden double cross", 20),
            _product(9, "Wooden Communion Set Double with Cup", 200, catalogue_stale=True)]


def _ctx(db=None, **kwargs):
    return tools.ToolContext(db=db, redis=None, wa_id="fictional-psid", channel="messenger",
                             currency="USD", market_locked=True, enquiry_subject=SUBJECT,
                             compact_catalog=True, outbox=[], **kwargs)


def _mock_catalog(monkeypatch, catalogue):
    loader = AsyncMock(return_value=catalogue)
    monkeypatch.setattr(tools.svc, "catalog_items", loader)
    return loader


def test_full_details_cannot_turn_partial_items_into_priced_model_evidence(monkeypatch):
    _mock_catalog(monkeypatch, _fixtures())
    ctx = _ctx(read_only=True)
    result = asyncio.run(tools._search_catalog({"query": "wooden communion set",
                                                "detail": "full", "currency": "KES"}, ctx))
    assert result["confirmation_required"] is True
    assert result["subject"] == SUBJECT
    assert result["currency"] == "USD"
    assert result["results"] == []
    assert len(result["candidate_hints"]) <= 3
    assert ctx.enquiry_unresolved and ctx.seen_products == []
    assert len(json.dumps(result)) < 900
    cards = asyncio.run(tools._send_product_cards({"products": ["Wooden tray"]}, ctx))
    assert cards["sent_cards"] == 0 and not ctx.outbox


def test_exact_current_complete_identity_keeps_its_own_price(monkeypatch):
    _mock_catalog(monkeypatch, _fixtures()[:-1] + [_product(10,
                  "Wooden Communion Set Double with Cup", 221)])
    ctx = _ctx(read_only=True)
    result = asyncio.run(tools._search_catalog({"query": "wooden communion set"}, ctx))
    assert not result.get("confirmation_required")
    assert len(result["results"]) == 1
    assert result["results"][0]["price"] == 221
    assert result["results"][0]["name"] == "Wooden Communion Set Double with Cup"
    assert [p["hub_product_id"] for p in ctx.seen_products] == [10]


def test_category_and_alias_fragments_cannot_manufacture_exact_identity():
    mixed = _product(3, "Wooden Communion Set",
                     170, aliases=["double", "cup"],
                     translated_names=["wooden communion set"])
    assert tools._enquiry_candidates(SUBJECT, [mixed])[0] == []


class _ConversationDB:
    def __init__(self):
        self.conv = SimpleNamespace(id="conv1", channel="messenger",
                                    wa_id=None, external_id="fictional-psid",
                                    person_id=None, intercept_mode=InterceptMode.ai)
        self.rows = []
        self.rollback = AsyncMock()
        self.commit = AsyncMock()

    async def execute(self, *_args, **_kwargs):
        return SimpleNamespace(scalars=lambda: SimpleNamespace(first=lambda: self.conv))

    def add(self, row):
        self.rows.append(row)


def test_exact_staff_request_recorded_once_and_no_false_delivery_claim(monkeypatch):
    db = _ConversationDB()
    state = SimpleNamespace(next_action=None)
    mock_demand = AsyncMock(return_value=True)
    monkeypatch.setattr(demand, "record", mock_demand)
    loader = _mock_catalog(monkeypatch, _fixtures())
    monkeypatch.setattr(deals, "open_deal_for", AsyncMock(return_value=state))

    async def open_check(session, conversation, item):
        state.next_action = {"kind": "team_check", "item": item}
        await session.commit()

    mock_check = AsyncMock(side_effect=open_check)
    monkeypatch.setattr(deals, "open_team_check", mock_check)
    ctx = _ctx(db)
    asyncio.run(tools._search_catalog({"query": "wooden communion set"}, ctx))
    ctx.outbox.append({"kind": "cards", "key": "incorrect"})
    out = asyncio.run(tools._check_availability({"item": "double wooden tray"}, ctx))
    assert out["team_check_recorded"] is True and out["item"] == SUBJECT
    assert out["already_open"] is False
    assert "substitutes" in out["note"]
    assert len(db.rows) == 1 and db.rows[0].media_type == "note"
    assert "Verify delivery" in db.rows[0].text
    assert "They were told" not in db.rows[0].text
    assert not ctx.outbox
    # Identical tool replay uses the same complete-subject state without reads/writes.
    assert asyncio.run(tools._check_availability({"item": "wooden tray"}, ctx)) == out
    assert loader.await_count == 1
    # A new customer turn can find the prior durable pending state.
    second = _ctx(db)
    second.enquiry_unresolved = True
    later = asyncio.run(tools._check_availability({"item": SUBJECT}, second))
    assert later["team_check_recorded"] is True and later["already_open"] is True
    assert mock_demand.await_count == mock_check.await_count == 1
    assert len(db.rows) == 1


def test_staff_check_commit_failure_never_reports_success(monkeypatch):
    db = _ConversationDB()
    monkeypatch.setattr(demand, "record", AsyncMock(return_value=True))
    monkeypatch.setattr(deals, "open_deal_for", AsyncMock(return_value=None))
    monkeypatch.setattr(deals, "open_team_check", AsyncMock(side_effect=RuntimeError("commit failed")))
    ctx = _ctx(db)
    ctx.enquiry_unresolved = True
    out = asyncio.run(tools._check_availability({"item": SUBJECT}, ctx))
    assert not out["team_check_recorded"] and not out["team_check_open"]
    assert not out["ok"]
    db.rollback.assert_awaited_once()


def test_unreadable_catalogue_returns_no_partial_evidence(monkeypatch):
    _mock_catalog(monkeypatch, None)
    ctx = _ctx(read_only=True)
    result = asyncio.run(tools.run_tool("search_catalog", {"query": SUBJECT}, ctx))
    assert result["confirmation_required"] and result["catalogue_unavailable"]
    assert result["results"] == []

def test_human_owned_conversation_never_records_automatic_check(monkeypatch):
    db = _ConversationDB()
    db.conv.intercept_mode = InterceptMode.human
    mock_demand = AsyncMock()
    mock_check = AsyncMock()
    monkeypatch.setattr(demand, "record", mock_demand)
    monkeypatch.setattr(deals, "open_team_check", mock_check)
    ctx = _ctx(db)
    ctx.enquiry_unresolved = True
    result = asyncio.run(tools._check_availability({"item": SUBJECT}, ctx))
    assert not result["team_check_recorded"] and not db.rows
    mock_demand.assert_not_awaited()
    mock_check.assert_not_awaited()


def test_multiple_current_complete_matches_are_not_substituted(monkeypatch):
    catalogue = [_product(20, "Wooden Communion Set Double with Cup", 100),
                 _product(21, "Wooden Communion Set Double with Cup (Large)", 220)]
    _mock_catalog(monkeypatch, catalogue)
    ctx = _ctx(read_only=True)
    result = asyncio.run(tools._search_catalog({"query": SUBJECT}, ctx))
    assert result["ambiguous_matches"] is True and result["results"] == []
    check = asyncio.run(tools._check_availability({"item": SUBJECT}, ctx))
    assert check["clarification_required"] and check["team_check_recorded"] is False
