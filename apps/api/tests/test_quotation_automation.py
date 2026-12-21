from app.services import quotation_automation as flow


def test_automatic_quote_requires_one_executable_catalogue_basket():
    command = flow.parse("Please send a quote for 2 x TRAY-001, 4 x CUP-002 for collection.")
    assert command.collection
    assert command.lines == [{"sku": "TRAY-001", "quantity": 2}, {"sku": "CUP-002", "quantity": 4}]
    assert not flow.parse("Quote 2 x TRAY-001, 3 x tray-001 for collection")
    assert not flow.parse("Quote 2 x TRAY-001, perhaps another cup for collection")
    assert not flow.parse("Send quotes for 8 silver or gold trays and 350 cups")
    draft = flow.parse("Quote 8 x TRAY-001")
    assert draft and not draft.collection


def test_explicit_revisions_change_only_the_requested_basket_line():
    original = [{"sku": "TRAY-001", "quantity": 2}, {"sku": "CUP-002", "quantity": 4}]
    add = flow.parse("Add 1 x KETTLE-03 to quote QUO-2026-0042 rev 2")
    current = flow.revise(original, add)
    assert current[-1] == {"sku": "KETTLE-03", "quantity": 1}
    assert len(original) == 2
    changed = flow.revise(current, flow.parse("Change CUP-002 to 3 on QUO-2026-0042 rev 3"))
    assert changed[1] == {"sku": "CUP-002", "quantity": 3}
    removed = flow.revise(changed, flow.parse("Remove TRAY-001 from quotation QUO-2026-0042 revision 4"))
    assert [line["sku"] for line in removed] == ["CUP-002", "KETTLE-03"]
    assert flow.revise(original[:1], flow.parse("Remove TRAY-001 from QUO-2026-0042 rev 5")) is None
    assert flow.parse("I accept QUO-2026-0042 rev 5").revision == 5
    assert flow.parse("I accept QUO-2026-0042") is None
    assert flow.parse("I accept QUO-2026-0042 rev 5 but remove the cups") is None


def test_payment_link_needs_a_verified_invoice_and_issued_quote_needs_a_token(monkeypatch):
    monkeypatch.setattr(flow.settings, "hub_api_url", "https://hub.example.invalid")
    token = "FictionalToken_01" * 4
    assert flow._customer_reply({"status": "draft", "quotation_id": 1}) is None
    assert flow._customer_reply({"status": "converted", "pay_token": token}) is None
    assert "https://hub.example.invalid/pay/" + token in flow._customer_reply({
        "status": "converted", "invoice_number": "INV-DEMO", "pay_token": token,
    })
    assert "https://hub.example.invalid/quote/" + token in flow._customer_reply({
        "status": "sent", "quote_number": "QUO-2026-0042", "revision": 3, "quote_token": token,
    })


def test_receipt_fallback_uses_the_official_order_link_for_a_signed_hub_event(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from app.services.hub_events import _receipt_link_for

    db = Mock()
    rows = Mock()
    rows.scalar_one_or_none.return_value = None
    db.execute = AsyncMock(return_value=rows)
    monkeypatch.setattr(flow.settings, "hub_api_url", "https://hub.example.invalid")
    event = {"order_number": "DEMO-02", "invoice_number": "INV-02", "receipt_number": "RCP-02",
             "public_url": "https://hub.example.invalid/order/FictionalReceiptToken"}
    assert asyncio.run(_receipt_link_for(db, None, event)) == event["public_url"]
    assert not asyncio.run(_receipt_link_for(db, None, event | {"receipt_number": None}))
    assert not asyncio.run(_receipt_link_for(db, None, event | {"public_url": "https://elsewhere.invalid/order/token"}))
