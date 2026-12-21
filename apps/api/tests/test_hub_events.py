"""Phase A — hub event agency: celebrations are Neema's, disappointments are
the human's; window/quiet-hour laws enforced; idempotent everywhere."""
import asyncio
import hashlib
import hmac
import json
import types
from datetime import datetime, timezone, timedelta

import pytest

from app.core.config import settings
from app.services import hub_events as he


@pytest.fixture(autouse=True)
def _opt_out_preference_is_readable(monkeypatch):
    """Slice 5 (2026-11-06): an opt-out preference that cannot be READ now
    means "do not send" (three-state read, fail closed). These worlds never
    modelled the read at all, so it answers a readable "no" unless a test
    patches the read itself."""
    async def _no(db, redis, conv):
        return "no"
    monkeypatch.setattr("app.services.intent.opt_out_state", _no)


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "hub_events_secret", "topsecret", raising=False)


class _Redis:
    def __init__(self):
        self.store, self.published, self.z = {}, [], {}
    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.store: return False
        self.store[k] = v; return True
    async def publish(self, ch, msg): self.published.append((ch, json.loads(msg)))
    async def zadd(self, k, mapping): self.z.setdefault(k, {}).update(mapping)
    async def zrangebyscore(self, k, lo, hi):
        return [m for m, s in self.z.get(k, {}).items() if lo <= s <= hi]
    async def zrem(self, k, m): self.z.get(k, {}).pop(m, None)


def test_signature_verification():
    from app.routers.hub_events import _valid_signature
    body = b'{"id":"e1","type":"order.paid"}'
    good = "sha256=" + hmac.new(b"topsecret", body, hashlib.sha256).hexdigest()
    assert _valid_signature(body, good)
    assert not _valid_signature(body, "sha256=deadbeef")
    assert not _valid_signature(body, None)


def test_quiet_hours_and_next_morning():
    two_am = datetime(2026, 7, 30, 23, 0, tzinfo=timezone.utc)     # 02:00 NBO
    noon = datetime(2026, 7, 30, 9, 0, tzinfo=timezone.utc)        # 12:00 NBO
    nine_pm = datetime(2026, 7, 30, 18, 30, tzinfo=timezone.utc)   # 21:30 NBO
    assert he.is_quiet_hours(two_am) and he.is_quiet_hours(nine_pm)
    assert not he.is_quiet_hours(noon)
    m = he.next_morning_utc(two_am)
    assert (m + timedelta(hours=3)).hour == 8                      # 08:00 NBO


def test_briefs_are_specific():
    b = he.brief_for({"type": "order.paid", "order_number": "ORD-9",
                      "amount": 12000, "currency": "KES"})
    assert "ORD-9" in b and "KES 12,000" in b
    s = he.brief_for({"type": "order.shipped", "order_number": "ORD-9",
                      "tracking": "DHL123"})
    assert "DHL123" in s and "reply when it arrives" in s
    completed = {"type": "order.delivered", "order_number": "ORD-9", "status": "completed"}
    assert "marked ORD-9 complete" in he.brief_for(completed)
    assert "reply once they have received it" in he.brief_for(completed)
    assert "shows as DELIVERED" in he.brief_for({**completed, "fulfillment_status": "delivered"})
    assert he.brief_for({"type": "bogus"}) is None


def test_unknown_and_duplicate_events_are_dropped():
    r = _Redis()
    out = asyncio.run(he.handle_event(None, r, {"id": "e1", "type": "weird.event"}))
    # Subset, not exact equality: the payload also reports whether the state
    # mirror ran, and an unrecognised event with no order identifier mirrors
    # nothing. Pinning the exact dict made a diagnostic key a breaking change.
    assert out["handled"] is False
    assert out["reason"] == "unknown_event"
    assert out.get("mirrored") is False
    # burn e2, then redeliver
    asyncio.run(r.set("hubevent:seen:e2", "1"))
    out = asyncio.run(he.handle_event(None, r, {"id": "e2", "type": "order.paid"}))
    assert out["reason"] == "duplicate"


def test_celebrate_routes_and_paid_guard(monkeypatch):
    r = _Redis()
    conv = types.SimpleNamespace(id="c1", channel="whatsapp", wa_id="254700000001",
                                 external_id=None, person_id="p1", contact_name="Moses")
    sent = []

    async def fake_within(db, c): return True
    async def fake_compose(db, redis, c, brief): return "Asante! Payment received 🙏"
    async def fake_send(to, text, context_wamid=None):
        sent.append(("wa", to, text))
        return "wamid.CELEBRATE1"
    async def fake_save(db, redis, to, text, waba_msg_id=None, **k):
        sent.append(("save", to, text, waba_msg_id))
    monkeypatch.setattr(he, "_within_window", fake_within)
    monkeypatch.setattr(he, "_compose_announcement", fake_compose)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    from app.services import messaging as svc
    monkeypatch.setattr(svc, "_send_waba", fake_send)
    monkeypatch.setattr(svc, "save_outbound_message", fake_save)

    ev = {"id": "e3", "type": "order.paid", "order_number": "ORD-1"}
    out = asyncio.run(he._celebrate(None, r, conv, ev))
    assert out == {"handled": True, "sent": "freeform", "customer_told": True}
    assert sent[0][0] == "wa" and "Asante" in sent[0][2]
    # The Graph wamid must land on the saved row — that's what makes the
    # message reply-quotable by the customer later.
    assert sent[1][0] == "save" and sent[1][3] == "wamid.CELEBRATE1"

    # The SAME order paid again (hub + mpesa double-report) → guarded.
    out2 = asyncio.run(he._celebrate(None, r, conv, dict(ev, id="e4")))
    assert out2["reason"] == "already_celebrated"


def test_outside_window_uses_template_or_human(monkeypatch):
    r = _Redis()
    conv = types.SimpleNamespace(id="c1", channel="whatsapp", wa_id="254700000001",
                                 external_id=None, person_id="p1", contact_name="Moses M")
    async def fake_within(db, c): return False
    monkeypatch.setattr(he, "_within_window", fake_within)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    tsent = []
    from app.services import messaging as svc
    async def fake_tmpl(to, name, lang, params=None):
        tsent.append((to, name, lang, params))
        return {"messages": [{"id": "wamid.TPL1"}]}
    async def fake_save(db, redis, to, text, waba_msg_id=None, **k):
        tsent.append(("save", text, waba_msg_id))
    monkeypatch.setattr(svc, "send_wa_template", fake_tmpl, raising=False)
    monkeypatch.setattr(svc, "save_outbound_message", fake_save)

    async def destination(db, conversation, event):
        return "12 Fixture Road, Fixture City"

    monkeypatch.setattr(he, "_shipment_destination", destination)
    monkeypatch.setattr(settings, "wa_event_template", "order_update", raising=False)
    out = asyncio.run(he._celebrate(None, r, conv,
                                    {"id": "e5", "type": "order.shipped",
                                     "order_number": "ORD-2"}))
    assert out["sent"] == "template"
    # (to, template, lang, params) — the REAL signature; the lang slot once
    # swallowed the params list and would have failed at the Graph.
    assert tsent[0][1] == "order_update"
    assert tsent[0][2] == settings.wa_event_lang
    assert tsent[0][3][0] == "Moses"
    assert "shipped" in tsent[0][3][2]
    # Template sends carry a wamid too — stamped so the row is reply-quotable.
    assert tsent[1][0] == "save" and tsent[1][2] == "wamid.TPL1"
    assert "12 Fixture Road, Fixture City" in tsent[0][3][2]
    assert "reply when it arrives" in tsent[0][3][2]
    tsent.clear()
    out = asyncio.run(he._celebrate(None, r, conv,
                                    {"id": "e5-completed", "type": "order.delivered",
                                     "status": "completed", "order_number": "ORD-2"}))
    assert out["sent"] == "template"
    assert "marked complete" in tsent[0][3][2]
    assert "reply once you have received it" in tsent[0][3][2]
    assert "delivered" not in tsent[0][3][2]

    # No template configured → dashboard notification, never a policy breach.
    monkeypatch.setattr(settings, "wa_event_template", "", raising=False)
    out2 = asyncio.run(he._celebrate(None, r, conv,
                                     {"id": "e6", "type": "order.shipped"}))
    assert out2["sent"] == "notified_human"
    assert any(p[1]["type"] == "hub_event" for p in r.published)


def test_shipping_address_requires_the_exact_order_and_recipient(monkeypatch):
    from app.services import payment_picker

    phone = "12025550163"
    row = types.SimpleNamespace(hub_order_id=19, hub_order_number="ORD-19",
                                hub_push_status="pushed", wa_id=phone)
    event = {"type": "order.shipped", "hub_order_id": 19, "order_number": "ORD-19",
             "customer_phone": "+" + phone}
    conv = types.SimpleNamespace(channel="whatsapp", wa_id=phone)
    order = {"status": "shipped", "shipping_address_line1": "12 Fixture Road",
             "shipping_city": "Fixture City", "billing_address_line1": "Billing only"}

    async def rows(db, ev):
        return [row]

    async def detail(client, oid, number):
        assert (oid, number) == (19, "ORD-19")
        return order

    monkeypatch.setattr(he, "_order_rows", rows)
    monkeypatch.setattr(payment_picker, "order_detail", detail)
    monkeypatch.setattr(settings, "hub_api_url", "http://127.0.0.1")
    monkeypatch.setattr(settings, "hub_api_token", "local-test")

    assert asyncio.run(he._shipment_destination(object(), conv, event)) == "12 Fixture Road, Fixture City"
    other = types.SimpleNamespace(channel="whatsapp", wa_id="12025550173")
    assert asyncio.run(he._shipment_destination(object(), other, event)) == ""
    order["shipping_address_line1"] = None
    assert asyncio.run(he._shipment_destination(object(), conv, event)) == ""


def test_quiet_hours_defers_and_drains(monkeypatch):
    r = _Redis()
    conv = types.SimpleNamespace(id="c1", channel="whatsapp", wa_id="254700000001",
                                 external_id=None, person_id="p1", contact_name=None)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: True)
    ev = {"id": "e7", "type": "order.paid", "order_number": "ORD-3",
          "customer_phone": "+254700000001"}
    out = asyncio.run(he._celebrate(None, r, conv, ev))
    assert out == {"handled": True, "deferred": "quiet_hours"}
    assert r.z[he.DEFER_ZSET]
    # REGRESSION (found live): deferring must NOT burn the paid guard, or the
    # morning drain finds its own footprint and swallows the thank-you.
    assert not any(k.startswith("celebrated:paid:") for k in r.store)


def test_escalation_reasons_cover_all_disappointments():
    for t in he.ESCALATE:
        assert t in he._ESCALATE_REASON


def test_deferred_paid_event_sends_in_the_morning(monkeypatch):
    """The full night→morning cycle: quiet-hours defer, then the drained event
    actually SENDS (the live bug: the guard burned at defer time)."""
    r = _Redis()
    conv = types.SimpleNamespace(id="c1", channel="whatsapp", wa_id="254700000001",
                                 external_id=None, person_id="p1", contact_name="Moses")
    ev = {"id": "e9", "type": "order.paid", "order_number": "ORD-9"}

    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: True)
    out = asyncio.run(he._celebrate(None, r, conv, ev))
    assert out["deferred"] == "quiet_hours"

    # morning
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    sent = []
    async def fake_within(db, c): return True
    async def fake_compose(db, redis, c, brief): return "Asante! 🙏"
    async def fake_send(to, text, context_wamid=None): sent.append(text)
    async def fake_save(db, redis, to, text, waba_msg_id=None, **k): pass
    monkeypatch.setattr(he, "_within_window", fake_within)
    monkeypatch.setattr(he, "_compose_announcement", fake_compose)
    from app.services import messaging as svc
    monkeypatch.setattr(svc, "_send_waba", fake_send)
    monkeypatch.setattr(svc, "save_outbound_message", fake_save)

    out = asyncio.run(he._celebrate(None, r, conv, ev))
    assert out == {"handled": True, "sent": "freeform", "customer_told": True}
    assert sent == ["Asante! 🙏"]


# ── State mirroring (the 85%-loss fix) ───────────────────────────────────────


@pytest.mark.asyncio
async def test_mirror_writes_hub_truth_without_touching_our_triage_flag():
    """OrderEvent.status is an operator's hand-set flag; hub state is separate.
    Clobbering it would throw away human work."""
    from app.services import hub_events

    row = types.SimpleNamespace(
        hub_order_id=642, hub_order_number="WA-260812-EAVMJ", hub_push_status="pushed",
        status="needs_follow_up",                      # the operator's own triage flag
        hub_status=None, hub_payment_status=None, hub_fulfillment_status=None,
        hub_public_url=None, hub_status_at=None, state={})
    captured = {}

    class _DB:
        async def execute(self, stmt):
            class R:
                def scalars(self_inner):
                    return types.SimpleNamespace(all=lambda: [row])
            return R()
        async def commit(self):
            captured["committed"] = True

    import sqlalchemy.orm.attributes as _attrs
    real = _attrs.flag_modified
    _attrs.flag_modified = lambda *a, **k: None        # the row here is a plain object
    try:
        ok = await hub_events._mirror_order_state(_DB(), {
            "order_number": "WA-260812-EAVMJ",
            "hub_order_id": 642,
            "status": "confirmed",
            "payment_status": "pending",
            "public_url": "https://hub.bethanyhouse.co.ke/order/" + "a" * 48,
        })
    finally:
        _attrs.flag_modified = real

    assert ok is True
    assert captured.get("committed")
    assert row.hub_status == "confirmed" and row.hub_payment_status == "pending"
    assert row.hub_public_url.endswith("a" * 48)
    # The operator's own column is never written.
    assert row.status == "needs_follow_up"


@pytest.mark.asyncio
async def test_mirror_is_a_noop_without_an_identifier():
    from app.services import hub_events

    class _DB:
        async def execute(self, stmt):
            raise AssertionError("must not touch the database")
        async def commit(self):
            raise AssertionError("must not commit")

    assert await hub_events._mirror_order_state(_DB(), {"status": "confirmed"}) is False


def test_confirmed_mirrors_quietly():
    """order.confirmed must update state and send the customer NOTHING — they
    already got the thank-you when they paid."""
    from app.services import hub_events

    assert "order.confirmed" in hub_events.QUIET
    assert "order.confirmed" not in hub_events.CELEBRATE
    assert "order.confirmed" not in hub_events.ESCALATE


def test_every_celebrate_branch_says_whether_the_customer_was_told(monkeypatch):
    """W9-1 (verification pass 4 found only 2 of 7 branches asserted): the
    opted-out, rules-held, unknown-delivery and template branches each say
    the truth about `customer_told` — False, False, None, True."""
    from app.core.config import settings
    from app.services import messaging as svc
    from app.services import intent as _intent

    conv = types.SimpleNamespace(id="c1", channel="whatsapp", wa_id="254700000001",
                                 external_id=None, person_id="p1", contact_name="Moses")
    notes, saved = [], []

    async def fake_notify(redis, title, body, c): notes.append(title)
    async def fake_save(db, redis, to, text, waba_msg_id=None, **k): saved.append((text, waba_msg_id))
    async def fake_save_ch(db, redis, ch, to, text, **k): saved.append((text, None))
    monkeypatch.setattr(he, "_notify_agents", fake_notify)
    monkeypatch.setattr(svc, "save_outbound_message", fake_save)
    monkeypatch.setattr(svc, "save_outbound_channel_message", fake_save_ch)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: False)
    ev = {"id": "e9", "type": "order.shipped", "order_number": "ORD-9"}
    async def within(db, c): return True
    monkeypatch.setattr(he, "_within_window", within)

    # 1. opted out: a person is told, the customer is not
    async def opted(db, redis, c, **kw): return True
    monkeypatch.setattr(_intent, "opted_out", opted)
    out = asyncio.run(he._celebrate(None, _Redis(), conv, ev))
    assert out["sent"] == "notified_human" and out["customer_told"] is False and out["reason"] == "opted_out"
    async def not_opted(db, redis, c, **kw): return False
    monkeypatch.setattr(_intent, "opted_out", not_opted)

    # 2. in window, the drafted announcement thanks for a payment the event never said → held by the rules
    async def compose_paid(db, redis, c, brief): return "Thank you for your payment! Your order ORD-9 has shipped."
    monkeypatch.setattr(he, "_compose_announcement", compose_paid)
    sends = []
    async def never_send(to, text, context_wamid=None):
        sends.append(text)
        return "wamid"
    monkeypatch.setattr(svc, "_send_waba", never_send)
    out = asyncio.run(he._celebrate(None, _Redis(), conv, ev))
    assert out["sent"] == "notified_human" and out["customer_told"] is False and out["reason"].startswith("rules:")
    assert sends == [] and any(t.startswith("✋") for t in notes)

    # 3. in window, a clean announcement whose delivery outcome is unknown → told None, never resent
    async def compose_ok(db, redis, c, brief): return "Good news — your order ORD-9 has shipped."
    monkeypatch.setattr(he, "_compose_announcement", compose_ok)
    async def unknown_send(to, text, context_wamid=None): raise svc.SendOutcomeUnknown("timeout")
    monkeypatch.setattr(svc, "_send_waba", unknown_send)
    out = asyncio.run(he._celebrate(None, _Redis(), conv, ev))
    assert out == {"handled": True, "sent": "unknown", "customer_told": None}
    assert saved and saved[-1][1] is None

    # 4. outside the window with an event template → the template told them
    async def outside(db, c): return False
    monkeypatch.setattr(he, "_within_window", outside)
    monkeypatch.setattr(settings, "wa_event_template", "order_update", raising=False)
    from app.services import templates as _templates
    async def fake_tpl_send(to, name, params): return ("rendered body", "wamid.T1", {"name": name})
    monkeypatch.setattr(_templates, "send", fake_tpl_send)
    monkeypatch.setattr(_templates, "meta", lambda tpl, params: {"template": tpl}, raising=False)
    out = asyncio.run(he._celebrate(None, _Redis(), conv, ev))
    assert out == {"handled": True, "sent": "template", "customer_told": True}
    assert saved[-1] == ("rendered body", "wamid.T1")
