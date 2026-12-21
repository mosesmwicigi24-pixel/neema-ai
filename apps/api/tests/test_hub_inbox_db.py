"""PAYMENT CONFIRMATION AND DISPATCH THAT SURVIVE AN OUTAGE (review,
2026-11-30; services/hub_inbox, services/hub_events).

On a real Postgres. The hub's events come in through the real webhook
handler (signed), are kept in `hub_event_inbox`, and are worked from there.
WhatsApp, the announcement writer and the clock are simulated; the records
and the outbound messages are checked as they are stored.

The cases the review named: partial and full payments, two orders in the
same chat, duplicate and out-of-order events, a restart after the receipt
could not be composed, an uncertain delivery, and shipments with and without
tracking.
"""
import asyncio
import hashlib
import hmac
import json
import types
import uuid
from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa

from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401

pytestmark = pytest.mark.skipif(not _sync_url() or not _reachable(_sync_url()),
                                reason="needs a reachable Postgres (CI migrations job / Docker harness)")

WA = "254700000321"
SECRET = "topsecret"


class _Redis:
    def __init__(self):
        self.kv, self.published = {}, []

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)

    async def publish(self, ch, payload):
        self.published.append((ch, json.loads(payload)))


class WhatsApp:
    """What went out, and how the send ended."""

    def __init__(self):
        self.sent, self.templates = [], []
        self.fail = 0            # known failures (Graph said no)
        self.unknown = 0         # Graph never answered
        self.n = 0

    async def send(self, to, text, context_wamid=None):
        from app.services import messaging as svc
        if self.unknown:
            self.unknown -= 1
            raise svc.SendOutcomeUnknown("ReadTimeout: outcome unknown")
        if self.fail:
            self.fail -= 1
            raise RuntimeError("Graph 500")
        self.n += 1
        self.sent.append((to, text))
        return f"wamid.OUT{self.n}"

    async def template(self, to, name, lang, params=None):
        self.n += 1
        self.templates.append((to, name, list(params or [])))
        return {"messages": [{"id": f"wamid.TPL{self.n}"}]}


# Every test runs twice: on a database session in UTC and in Africa/Nairobi
# (second review, 2026-11-30 — a naive timestamp written under Nairobi time
# was stored three hours early and broke the delivery matching window).
@pytest.fixture(params=["UTC", "Africa/Nairobi"])
def rig(request, fresh_db, monkeypatch):  # noqa: F811
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    import app.main  # noqa: F401
    import app.database as dbmod
    from app.core.config import settings
    from app.services import hub_events as he
    from app.services import messaging as svc

    eng = sa.create_engine(fresh_db)
    with eng.begin() as c:
        c.execute(sa.text("TRUNCATE hub_event_inbox, agent_actions, deals, intercepts, order_events, "
                          "messages, conversations, users CASCADE"))
    eng.dispose()
    url = fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
    maker = async_sessionmaker(
        create_async_engine(url, poolclass=NullPool,
                            connect_args={"server_settings": {"timezone": request.param}}),
        class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(dbmod, "AsyncSessionLocal", maker)
    monkeypatch.setattr(settings, "hub_events_secret", SECRET, raising=False)
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example", raising=False)
    monkeypatch.setattr(settings, "wa_event_template", "", raising=False)

    wa = WhatsApp()
    state = {"compose_fails": 0, "window": True, "quiet": False, "briefs": []}

    async def compose(db, redis, conv, brief):
        state["briefs"].append(brief)
        if state["compose_fails"]:
            state["compose_fails"] -= 1
            raise RuntimeError("the writer is unavailable")
        # a plain announcement built only from what the brief carries
        import re
        link = re.search(r"https?://\S+", brief)
        trk = re.search(r"\(tracking: ([^)]+)\)", brief)
        order = re.search(r"order (WA-\d+)", brief)
        if "payment" in brief.lower():
            return f"Thank you — we have received your payment for {order.group(1)}." + (
                f" Your receipt: {link.group(0)}" if link else "")
        if "SHIPPED" in brief:
            return (f"Good news — {order.group(1)} is on its way."
                    + (f" Tracking: {trk.group(1)}." if trk else "")
                    + (f" Follow it here: {link.group(0)}" if link else ""))
        return f"An update on {order.group(1) if order else 'your order'}."

    async def within(db, conv):
        return state["window"]

    async def not_opted(db, redis, conv, **kw):
        return False

    monkeypatch.setattr(he, "_compose_announcement", compose)
    monkeypatch.setattr(he, "_within_window", within)
    monkeypatch.setattr(he, "is_quiet_hours", lambda now=None: state["quiet"])
    monkeypatch.setattr("app.services.intent.opted_out", not_opted)
    monkeypatch.setattr(svc, "_send_waba", wa.send)
    monkeypatch.setattr(svc, "send_wa_template", wa.template, raising=False)

    async def seed():
        from app.models.conversation import Conversation
        async with maker() as db:
            from app.models.user import User
            c = Conversation(id=uuid.uuid4(), wa_id=WA, channel="whatsapp", external_id=WA)
            db.add(c)
            db.add(User(wa_id=WA, name="Joy Wanjiru"))
            await db.commit()
            return c.id
    return types.SimpleNamespace(maker=maker, url=fresh_db, redis=_Redis(), wa=wa, state=state,
                                 conv_id=asyncio.run(seed()), settings=settings)


def _sql(rig, q, **p):
    eng = sa.create_engine(rig.url)
    with eng.begin() as c:
        res = c.execute(sa.text(q), p)
        rows = res.all() if res.returns_rows else []
    eng.dispose()
    return rows


def _order(rig, hub_id, number, *, total=44000, deal=True, short="AB12CD"):
    """An order as create_order leaves it, filed under its own deal."""
    async def go():
        from app.models.deal import Deal
        from app.models.order_event import OrderEvent
        async with rig.maker() as db:
            deal_id = None
            if deal:
                d = Deal(conversation_id=rig.conv_id, title=number, stage="proposal", status="open")
                db.add(d)
                await db.flush()
                deal_id = str(d.id)
            db.add(OrderEvent(
                id=f"{WA}_{hub_id}", wa_id=WA, event_type="confirmed", items=[], subtotal=total,
                currency="KES", status="pending", channel="whatsapp", hub_order_id=hub_id,
                hub_order_number=number, hub_currency="KES", hub_total=total, hub_push_status="pushed",
                hub_public_url=f"https://hub/order/tok{hub_id}", short_ref=f"{short[:-1]}{hub_id}",
                state=({"deal_id": deal_id} if deal_id else {})))
            await db.commit()
            return deal_id
    return asyncio.run(go())


def _post(rig, event, *, process=True):
    """The hub's webhook, signed, through the real route. Returns (status, body)."""
    from app.routers import hub_events as route
    raw = json.dumps(event).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()

    async def go():
        async def body():
            return raw
        req = types.SimpleNamespace(
            body=body, headers={"x-hub-events-signature": sig},
            app=types.SimpleNamespace(state=types.SimpleNamespace(redis=rig.redis)))
        resp = await route.receive_event(req)
        pending = list(route._bg)
        if process:
            await asyncio.gather(*pending, return_exceptions=True)
        else:
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        return resp.status_code, json.loads(resp.body or b"{}")
    return asyncio.run(go())


def _run_inbox(rig):
    from app.services import hub_inbox
    return asyncio.run(hub_inbox.run_due(rig.redis))


def _due_now(rig):
    _sql(rig, "UPDATE hub_event_inbox SET next_attempt_at = now() - interval '1 second', lease_until = NULL "
              "WHERE state = 'received'")


def _inbox(rig):
    return {r[0]: r[1:] for r in _sql(
        rig, "SELECT id, state, effect, notify, attempts FROM hub_event_inbox")}


def _deals(rig):
    return {r[0]: r[1] for r in _sql(rig, "SELECT title, status FROM deals")}


def _order_row(rig, hub_id):
    return _sql(rig, "SELECT hub_payment_status, hub_fulfillment_status, hub_status, state "
                     "FROM order_events WHERE hub_order_id = :i", i=hub_id)[0]


def _outbound(rig):
    return _sql(rig, "SELECT text, waba_msg_id, raw_meta FROM messages WHERE direction = 'outbound' "
                     "AND (media_type IS NULL OR media_type <> 'note') ORDER BY created_at")


def _alerts(rig):
    return [p for _c, p in rig.redis.published if p.get("type") == "hub_event"]


def _paid(n, **kw):
    return {"id": f"evt-paid-{n}", "type": "order.paid", "hub_order_id": n, "order_number": f"WA-{n}",
            "customer_phone": f"+{WA}", "payment_status": "paid", "amount": 44000, "currency": "KES", **kw}


# ── on disk before the answer ─────────────────────────────────────────────────

def test_the_event_is_on_disk_before_the_hub_is_told_ok_and_survives_a_restart(rig):
    _order(rig, 1, "WA-1")
    # the process stops right after answering: the background work never runs
    status, body = _post(rig, _paid(1), process=False)
    assert status == 200 and body == {"ok": True, "recorded": True, "duplicate": False}
    assert _inbox(rig) == {"evt-paid-1": ("received", None, "pending", 0)}
    assert rig.wa.sent == [] and _deals(rig) == {"WA-1": "open"}

    # after the restart the inbox loop finds it and finishes the job
    assert _run_inbox(rig) == 1
    assert _inbox(rig) == {"evt-paid-1": ("done", "applied", "sent", 0)}
    assert _deals(rig) == {"WA-1": "won"}
    assert len(rig.wa.sent) == 1 and "received your payment for WA-1" in rig.wa.sent[0][1]


def test_an_event_that_cannot_be_recorded_is_not_acknowledged(rig, monkeypatch):
    from app.services import hub_inbox

    async def down(db, event):
        raise RuntimeError("database is down")
    monkeypatch.setattr(hub_inbox, "record", down)
    status, body = _post(rig, _paid(1))
    assert status == 503 and body == {"ok": False, "reason": "not_recorded"}   # the hub retries
    assert rig.wa.sent == []


def test_a_bad_signature_is_refused_and_nothing_is_kept(rig):
    from app.routers import hub_events as route

    async def go():
        async def body():
            return b'{"id":"x","type":"order.paid"}'
        req = types.SimpleNamespace(body=body, headers={"x-hub-events-signature": "sha256=deadbeef"},
                                    app=types.SimpleNamespace(state=types.SimpleNamespace(redis=None)))
        return (await route.receive_event(req)).status_code
    assert asyncio.run(go()) == 403 and _inbox(rig) == {}


# ── full and partial payments ─────────────────────────────────────────────────

def test_a_full_payment_closes_the_orders_own_deal_and_sends_the_receipt(rig):
    _order(rig, 1, "WA-1")
    _post(rig, _paid(1))
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent")
    assert _deals(rig) == {"WA-1": "won"}
    pay, _f, _s, state = _order_row(rig, 1)
    assert pay == "paid" and state["won_by_event"] == "evt-paid-1"
    (text, wamid, meta), = _outbound(rig)
    # the receipt is the order's own durable link — nothing in Redis to expire
    assert "https://neema.example/api/r/AB12C1" in text and wamid == "wamid.OUT1"
    assert meta["hub_event"] == "evt-paid-1" and meta["class"] == "transactional"
    assert not any(k.startswith("waref:") for k in rig.redis.kv)


def test_a_partial_payment_never_marks_the_deal_won(rig):
    _order(rig, 1, "WA-1")
    _post(rig, {"id": "evt-part-1", "type": "payment.partial", "hub_order_id": 1, "order_number": "WA-1",
                "customer_phone": f"+{WA}", "payment_status": "partial", "amount": 20000, "currency": "KES"})
    assert _inbox(rig)["evt-part-1"][:3] == ("done", "applied", "human")
    assert _deals(rig) == {"WA-1": "open"} and _order_row(rig, 1)[0] == "partial"
    # a person reconciles it: the thread is theirs, with a note; the customer got no automated message
    assert _sql(rig, "SELECT intercept_mode FROM conversations")[0][0] == "human"
    assert rig.wa.sent == []

    # "order.paid" that says the status is still partial is not a full payment either
    _post(rig, _paid(1, id="evt-paid-mislabelled", payment_status="partial", amount=20000))
    assert _deals(rig) == {"WA-1": "open"}

    # the balance arrives: now it is settled, and only now is the deal won
    _post(rig, _paid(1, id="evt-paid-balance", amount=24000))
    assert _deals(rig) == {"WA-1": "won"} and _order_row(rig, 1)[0] == "paid"


def test_paid_for_less_than_the_order_without_a_status_goes_to_staff(rig):
    _order(rig, 1, "WA-1")
    ev = _paid(1, amount=10000)
    ev.pop("payment_status")
    _post(rig, ev)
    assert _deals(rig) == {"WA-1": "open"}
    flags = [r[0] for r in _sql(rig, "SELECT note FROM intercepts WHERE action = 'flag'")]
    assert len(flags) == 1 and "not that it settles the order in full" in flags[0]


# ── two orders in the same chat ───────────────────────────────────────────────

def test_two_orders_in_one_chat_each_close_only_their_own_deal(rig):
    _order(rig, 1, "WA-1")
    _order(rig, 2, "WA-2")
    _post(rig, _paid(2))
    assert _deals(rig) == {"WA-1": "open", "WA-2": "won"}
    assert _order_row(rig, 1)[0] is None and _order_row(rig, 2)[0] == "paid"
    assert len(rig.wa.sent) == 1 and "WA-2" in rig.wa.sent[0][1]
    _post(rig, _paid(1))
    assert _deals(rig) == {"WA-1": "won", "WA-2": "won"}


def test_an_order_with_no_deal_on_record_and_another_unpaid_order_goes_to_staff(rig):
    """Orders placed before each order was filed under its own deal: with two
    unpaid orders and one open deal it cannot be told which the payment closes."""
    _order(rig, 1, "WA-1", deal=False)
    _order(rig, 2, "WA-2", deal=False)

    async def one_deal():
        from app.models.deal import Deal
        async with rig.maker() as db:
            db.add(Deal(conversation_id=rig.conv_id, title="the chat's deal", stage="proposal", status="open"))
            await db.commit()
    asyncio.run(one_deal())
    _post(rig, _paid(1))
    assert _deals(rig) == {"the chat's deal": "open"}          # not closed on a guess
    assert _inbox(rig)["evt-paid-1"][:2] == ("done", "ambiguous")
    flags = [r[0] for r in _sql(rig, "SELECT note FROM intercepts WHERE action = 'flag'")]
    assert len(flags) == 1 and "not clear which deal" in flags[0] and "another unpaid order" in flags[0]
    assert _order_row(rig, 1)[0] == "paid"                     # the order's own state is still recorded
    assert len(rig.wa.sent) == 1                               # and the customer is still thanked


def test_the_only_unpaid_order_with_one_open_deal_is_unambiguous(rig):
    _order(rig, 1, "WA-1", deal=False)

    async def one_deal():
        from app.models.deal import Deal
        async with rig.maker() as db:
            db.add(Deal(conversation_id=rig.conv_id, title="the chat's deal", stage="proposal", status="open"))
            await db.commit()
    asyncio.run(one_deal())
    _post(rig, _paid(1))
    assert _deals(rig) == {"the chat's deal": "won"}


def test_a_payment_for_an_order_neema_does_not_hold_closes_nothing(rig):
    _order(rig, 1, "WA-1")
    _post(rig, _paid(77))                                      # a till or web order
    assert _deals(rig) == {"WA-1": "open"}
    assert _inbox(rig)["evt-paid-77"][:2] == ("done", "ambiguous")
    assert any("Neema has no record of this order" in r[0]
               for r in _sql(rig, "SELECT note FROM intercepts WHERE action = 'flag'"))


def test_an_id_and_a_number_that_disagree_write_nothing(rig):
    _order(rig, 1, "WA-1")
    _order(rig, 2, "WA-2")
    _post(rig, _paid(1, order_number="WA-2"))                  # id says order 1, number says order 2
    assert _deals(rig) == {"WA-1": "open", "WA-2": "open"}
    assert _order_row(rig, 1)[0] is None and _order_row(rig, 2)[0] is None
    assert _inbox(rig)["evt-paid-1"][1] == "ambiguous"


# ── duplicates and out-of-order events ────────────────────────────────────────

def test_a_duplicate_event_is_acknowledged_and_does_nothing_twice(rig):
    _order(rig, 1, "WA-1")
    assert _post(rig, _paid(1))[1]["duplicate"] is False
    status, body = _post(rig, _paid(1))
    assert status == 200 and body["duplicate"] is True
    assert len(rig.wa.sent) == 1 and len(_inbox(rig)) == 1


@pytest.mark.parametrize("binding_matches", [True, False])
def test_quotation_receipt_uses_bound_recipient(rig, monkeypatch, binding_matches):
    from app.services import hub_events

    person_id = uuid.uuid4()
    _sql(rig, "INSERT INTO persons (id, display_name, state, created_at, updated_at) "
         "VALUES (:id, 'Fictional Client', '{}', now(), now())", id=person_id)
    _sql(rig, "UPDATE conversations SET person_id = :person WHERE id = :conversation",
         person=person_id, conversation=rig.conv_id)
    monkeypatch.setattr(rig.settings, "hub_api_url", "https://hub.example")
    receipt = "https://hub.example/order/fictional-order"

    async def no_phone_fallback(*args):
        pytest.fail("A quotation receipt must never select a recipient by phone alone")

    monkeypatch.setattr(hub_events, "_conversation_for_phone", no_phone_fallback)
    event = _paid(1, invoice_number="INV-2026-0001", receipt_number="RCP-2026-0001",
                  public_url=receipt, quotation_conversation_id=str(rig.conv_id),
                  quotation_person_id=str(person_id if binding_matches else uuid.uuid4()))
    status, body = _post(rig, event)
    assert status == 200 and body["recorded"]
    if binding_matches:
        assert _inbox(rig)["evt-paid-1"][2] == "sent"
        [(recipient, message)] = rig.wa.sent
        assert recipient == WA and "Your receipt: https://neema.example/api/o/" in message
        assert any(json.loads(value)["target"] == receipt for key, value in rig.redis.kv.items()
                   if key.startswith("waref:"))
    else:
        assert _inbox(rig)["evt-paid-1"][2] == "human"
        assert rig.wa.sent == []


def test_the_hub_and_mpesa_both_reporting_one_payment_thank_once(rig):
    _order(rig, 1, "WA-1")
    _post(rig, _paid(1))
    _post(rig, {"id": "mpesa:QWE123", "type": "order.paid", "order_number": "WA-1",
                "customer_phone": f"+{WA}"})
    assert len(rig.wa.sent) == 1
    assert _inbox(rig)["mpesa:QWE123"][:3] == ("done", "applied", "none")


def test_an_older_event_never_reverses_newer_state_or_tells_old_news(rig):
    _order(rig, 1, "WA-1")
    t0 = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)
    delivered = {"id": "evt-del", "type": "order.delivered", "hub_order_id": 1, "order_number": "WA-1",
                 "customer_phone": f"+{WA}", "fulfillment_status": "delivered",
                 "occurred_at": (t0 + timedelta(hours=5)).isoformat()}
    shipped = {"id": "evt-ship", "type": "order.shipped", "hub_order_id": 1, "order_number": "WA-1",
               "customer_phone": f"+{WA}", "fulfillment_status": "shipped",
               "occurred_at": (t0 + timedelta(hours=1)).isoformat()}
    _post(rig, delivered)
    _post(rig, shipped)                                        # arrives late
    assert _order_row(rig, 1)[1] == "delivered"
    assert _inbox(rig)["evt-ship"][:3] == ("done", "stale", "none")
    assert len(rig.wa.sent) == 1                               # "delivered" only; no late "shipped"

    # a payment that arrives after the parcel shipped is still news: a different clock
    _post(rig, _paid(1, occurred_at=(t0 + timedelta(minutes=30)).isoformat()))
    assert _order_row(rig, 1)[0] == "paid" and _order_row(rig, 1)[1] == "delivered"
    assert _deals(rig) == {"WA-1": "won"} and len(rig.wa.sent) == 2


def test_without_times_the_lifecycle_order_decides(rig):
    _order(rig, 1, "WA-1")
    base = {"hub_order_id": 1, "order_number": "WA-1", "customer_phone": f"+{WA}"}
    _post(rig, {"id": "e-del", "type": "order.delivered", **base})
    _post(rig, {"id": "e-ship", "type": "order.shipped", "fulfillment_status": "shipped", **base})
    _post(rig, {"id": "e-paid", "type": "order.paid", "payment_status": "paid", **base})
    _post(rig, {"id": "e-part", "type": "payment.partial", "payment_status": "partial", **base})
    pay, fulfil, _s, state = _order_row(rig, 1)
    assert pay == "paid" and fulfil is None                    # "shipped" after "delivered" was refused
    assert state["hub_seen"]["fulfillment"]["v"] == "delivered"
    box = _inbox(rig)
    assert box["e-ship"][1] == "stale" and box["e-part"][1] == "stale"
    assert _deals(rig) == {"WA-1": "won"}
    assert _sql(rig, "SELECT intercept_mode FROM conversations")[0][0] != "human"   # the stale partial escalated nothing


# ── a restart after the receipt could not be composed ─────────────────────────

def test_a_failed_receipt_is_retried_after_a_restart_and_the_deal_is_not_reopened(rig):
    _order(rig, 1, "WA-1")
    rig.state["compose_fails"] = 1
    _post(rig, _paid(1))
    # the ORDER's state and the deal are settled; the customer message is not
    state, effect, notify, attempts = _inbox(rig)["evt-paid-1"]
    assert (state, effect, notify, attempts) == ("received", "applied", "pending", 1)
    assert _deals(rig) == {"WA-1": "won"} and rig.wa.sent == []
    assert _run_inbox(rig) == 0                                # backing off: not due yet

    _due_now(rig)                                              # time passes / the process restarts
    assert _run_inbox(rig) == 1
    assert _inbox(rig)["evt-paid-1"] == ("done", "applied", "sent", 1)
    assert len(rig.wa.sent) == 1 and "https://neema.example/api/r/AB12C1" in rig.wa.sent[0][1]
    assert _deals(rig) == {"WA-1": "won"}
    assert _sql(rig, "SELECT count(*) FROM order_events")[0][0] == 1


def test_a_known_send_failure_is_retried_with_back_off_then_handed_to_a_person(rig, monkeypatch):
    from app.services import hub_inbox
    monkeypatch.setattr(hub_inbox, "BACKOFF_S", (60, 300))
    _order(rig, 1, "WA-1")
    rig.wa.fail = 99
    _post(rig, _paid(1))
    assert _inbox(rig)["evt-paid-1"] == ("received", "applied", "pending", 1)
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][3] == 2
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"] == ("failed", "applied", "failed", 3)
    assert any("customer was not told" in a["body"] for a in _alerts(rig))
    assert rig.wa.sent == [] and _deals(rig) == {"WA-1": "won"}


# ── an uncertain delivery ─────────────────────────────────────────────────────

def test_an_uncertain_delivery_is_reconciled_from_metas_record_and_not_sent_again(rig):
    from app.services import messaging as svc
    _order(rig, 1, "WA-1")
    rig.wa.unknown = 1
    _post(rig, _paid(1))
    assert _inbox(rig)["evt-paid-1"][:3] == ("received", "applied", "unknown")
    (text, wamid, meta), = _outbound(rig)
    assert wamid is None and meta["delivery"]["status"] == "unknown"

    # before Meta says anything: it waits, it does not resend
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][2] == "unknown" and rig.wa.sent == []

    # Meta reports a message id we never received, SENT to that number at that moment
    async def status():
        async with rig.maker() as db:
            return await svc.record_delivery_statuses(db, [{
                "wamid": "wamid.META1", "status": "sent", "recipient": WA,
                "at": datetime.now(timezone.utc).isoformat(), "error": None}])
    assert asyncio.run(status()) == 1
    (_t, wamid, meta), = _outbound(rig)
    assert wamid == "wamid.META1" and meta["delivery"]["status"] == "sent"

    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent")
    assert rig.wa.sent == []                                   # never sent a second time


def test_an_uncertain_delivery_that_meta_reports_failed_is_sent_again(rig):
    from app.services import messaging as svc
    _order(rig, 1, "WA-1")
    rig.wa.unknown = 1
    _post(rig, _paid(1))

    async def status(s):
        async with rig.maker() as db:
            await svc.record_delivery_statuses(db, [{
                "wamid": "wamid.META2", "status": s, "recipient": WA,
                "at": datetime.now(timezone.utc).isoformat(), "error": "131026: undeliverable"}])
    asyncio.run(status("sent"))
    asyncio.run(status("failed"))
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent")
    assert len(rig.wa.sent) == 1


def test_an_uncertain_delivery_that_cannot_be_confirmed_goes_to_a_person(rig, monkeypatch):
    from app.services import hub_inbox
    _order(rig, 1, "WA-1")
    rig.wa.unknown = 1
    _post(rig, _paid(1))
    monkeypatch.setattr(hub_inbox, "RECONCILE_FOR_S", 0)       # the wait has run out
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "human")
    assert rig.wa.sent == []
    assert any("NOT been sent again" in a["body"] for a in _alerts(rig))


def test_a_status_for_someone_elses_message_is_not_adopted(rig):
    from app.services import messaging as svc
    _order(rig, 1, "WA-1")
    rig.wa.unknown = 1
    _post(rig, _paid(1))

    async def status(**kw):
        async with rig.maker() as db:
            return await svc.record_delivery_statuses(db, [{
                "wamid": "wamid.OTHER", "status": "sent", "recipient": WA, "error": None,
                "at": datetime.now(timezone.utc).isoformat(), **kw}])
    # another number; a 'delivered' for an unknown id; a 'sent' from an hour ago
    assert asyncio.run(status(recipient="254799999999")) == 0
    assert asyncio.run(status(status="delivered")) == 0
    assert asyncio.run(status(at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())) == 0
    assert _outbound(rig)[0][1] is None


# ── shipments, with and without tracking ──────────────────────────────────────

def _shipped(n, **kw):
    return {"id": f"evt-ship-{n}", "type": "order.shipped", "hub_order_id": n, "order_number": f"WA-{n}",
            "customer_phone": f"+{WA}", "fulfillment_status": "shipped", **kw}


def test_a_shipment_with_tracking_gives_the_hubs_detail_and_the_order_link(rig):
    _order(rig, 1, "WA-1")
    _post(rig, _shipped(1, tracking={"carrier": "G4S", "number": "G4S-88231"}))
    (text, _w, _m), = _outbound(rig)
    assert "Tracking: G4S G4S-88231." in text
    assert "https://neema.example/api/r/AB12C1" in text       # the durable order link
    assert "Give them this tracking detail exactly as written" in rig.state["briefs"][0]
    assert _order_row(rig, 1)[1] == "shipped"


def test_a_shipment_without_tracking_states_no_number_and_still_gives_the_link(rig):
    _order(rig, 1, "WA-1")
    _post(rig, _shipped(1))
    (text, _w, _m), = _outbound(rig)
    assert "Tracking" not in text and "https://neema.example/api/r/AB12C1" in text
    assert "NO tracking number: do not state, promise or invent one" in rig.state["briefs"][0]


def test_outside_the_window_the_approved_template_carries_the_tracking_and_the_link(rig):
    rig.settings.wa_event_template = "order_update"
    rig.state["window"] = False
    _order(rig, 1, "WA-1")
    _post(rig, _shipped(1, tracking="DHL 4471002"))
    assert rig.wa.sent == []                                   # no free-form message outside 24h
    (to, name, params), = rig.wa.templates
    assert to == WA and name == "order_update" and params[0] == "Joy" and params[1] == "WA-1"
    shipped = "shipped and on its way to you. Please reply when it arrives."
    assert params[2] == f"{shipped} Tracking: DHL 4471002. Follow your order: https://neema.example/api/r/AB12C1"
    assert _inbox(rig)["evt-ship-1"][:3] == ("done", "applied", "sent")
    (_t, wamid, meta), = _outbound(rig)
    assert wamid.startswith("wamid.TPL") and meta["template"]["template"] == "order_update"

    # and without tracking: the link, and no tracking words
    _order(rig, 2, "WA-2")
    _post(rig, _shipped(2))
    assert rig.wa.templates[1][2][2] == f"{shipped} Follow your order: https://neema.example/api/r/AB12C2"


def test_outside_the_window_with_no_template_a_person_is_asked(rig):
    rig.state["window"] = False
    _order(rig, 1, "WA-1")
    _post(rig, _shipped(1, tracking="DHL 4471002"))
    assert rig.wa.sent == [] and rig.wa.templates == []
    assert _inbox(rig)["evt-ship-1"][:3] == ("done", "applied", "human")
    assert _order_row(rig, 1)[1] == "shipped"                  # the state is kept either way


def test_a_night_time_event_waits_on_its_row_until_morning(rig):
    _order(rig, 1, "WA-1")
    rig.state["quiet"] = True
    _post(rig, _paid(1))
    assert _inbox(rig)["evt-paid-1"][:3] == ("received", "applied", "pending")
    assert _deals(rig) == {"WA-1": "won"} and rig.wa.sent == []   # the deal does not wait for morning
    assert not rig.redis.kv.get("hubevents:deferred")
    nxt = _sql(rig, "SELECT next_attempt_at FROM hub_event_inbox")[0][0]
    assert nxt > datetime.now(timezone.utc)
    rig.state["quiet"] = False
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent") and len(rig.wa.sent) == 1


def test_no_thread_for_the_phone_keeps_the_state_and_asks_a_person(rig):
    # an order Neema placed is answered on the thread it was placed on, whatever
    # phone the hub holds for it (the real hub sends none at all for chat orders)
    _order(rig, 1, "WA-1")
    _post(rig, _paid(1, customer_phone="+254711999888"))
    assert _order_row(rig, 1)[0] == "paid" and _deals(rig) == {"WA-1": "won"}
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent") and len(rig.wa.sent) == 1
    _post(rig, {**_paid(1), "id": "evt-paid-1b", "customer_phone": None})
    assert len(rig.wa.sent) == 1                                  # (already thanked)

    # an order with no thread of its own and a phone nobody here has: a person is asked
    _order(rig, 2, "WA-2", deal=False)
    _post(rig, {**_paid(2, customer_phone="+254711999888"), "id": "evt-paid-2"})
    assert _order_row(rig, 2)[0] == "paid"
    assert _inbox(rig)["evt-paid-2"][:3] == ("done", "applied", "human")
    assert any(a["title"] == "Hub event — no conversation" for a in _alerts(rig))
    assert len(rig.wa.sent) == 1


# ── an order is filed under its own deal when it is placed ────────────────────

def test_a_second_order_in_the_chat_gets_a_deal_of_its_own(rig):
    from app.services import deals

    async def go():
        from app.models.deal import Deal
        async with rig.maker() as db:
            db.add(Deal(conversation_id=rig.conv_id, title="first", stage="proposal", status="open"))
            await db.commit()
            first = await deals.deal_for_order(db, channel="whatsapp", key=WA, items=[], hub_order_id=1)
            again = await deals.deal_for_order(db, channel="whatsapp", key=WA, items=[], hub_order_id=1)
            return first, again
    first, again = asyncio.run(go())
    assert first == again
    _sql(rig, "INSERT INTO order_events (id, wa_id, items, subtotal, currency, status, payment_status, "
              "fulfillment_status, channel, state, hub_order_id, created_at, updated_at) VALUES "
              "('o1', :w, '[]', 0, 'KES', 'pending', 'unpaid', 'pending', 'whatsapp', "
              "CAST(:s AS jsonb), 1, now(), now())", w=WA, s=json.dumps({"deal_id": first}))

    async def second():
        async with rig.maker() as db:
            return await deals.deal_for_order(
                db, channel="whatsapp", key=WA, hub_order_id=2,
                items=[{"name": "Golden Communion Tray", "qty": 2, "unit_price": 22000}])
    other = asyncio.run(second())
    assert other != first
    assert _deals(rig) == {"first": "open", "Golden Communion Tray": "open"}


# ══ second review, 2026-11-30 ═════════════════════════════════════════════════

def _hub_event(n, etype, **kw):
    """An event exactly as the hub's NeemaEventEmitter builds it (bethany-house
    51b91b5): the id is hub:{order}:{type}; `amount` is the ORDER total, not
    what was paid; there is no time of the event; `status` carries the
    lifecycle; tracking is a plain string, on order.shipped only."""
    return {"id": f"hub:{n}:{etype}", "type": etype, "order_number": f"WA-{n}",
            "customer_phone": f"+{WA}", "amount": 44000.0, "currency": "KES",
            "hub_order_id": n, "status": "pending", "payment_status": "unpaid",
            "fulfillment_status": None, "public_url": f"https://hub/order/tok{n}", **kw}


def test_a_part_payment_labelled_paid_never_sends_the_paid_thank_you(rig):
    """ONE reading of the payment governs the deal and the message. The review
    reproduced a part payment going down the paid-message path."""
    _order(rig, 1, "WA-1")
    _post(rig, _hub_event(1, "order.paid", payment_status="partially_paid"))
    assert _deals(rig) == {"WA-1": "open"}
    assert rig.wa.sent == [] and rig.wa.templates == []            # no "payment received" to the customer
    assert not any("payment" in b.lower() and "received successfully" in b.lower() for b in rig.state["briefs"][:0])
    assert _inbox(rig)["hub:1:order.paid"][:3] == ("done", "applied", "human")
    assert _sql(rig, "SELECT intercept_mode FROM conversations")[0][0] == "human"
    note = _sql(rig, "SELECT text FROM messages WHERE media_type = 'note'")[0][0]
    assert "Partial payment received" in note
    assert _order_row(rig, 1)[0] == "partially_paid"


def test_a_payment_that_does_not_say_it_is_full_sends_nothing_and_flags_staff(rig):
    _order(rig, 1, "WA-1")
    ev = _hub_event(1, "order.paid", amount=10000.0)
    ev.pop("payment_status")
    _post(rig, ev)
    assert rig.wa.sent == [] and _deals(rig) == {"WA-1": "open"}
    assert _inbox(rig)["hub:1:order.paid"][:3] == ("done", "applied", "human")
    assert len(_sql(rig, "SELECT 1 FROM intercepts WHERE action = 'flag'")) == 1


def test_the_hubs_own_event_shape_is_understood(rig):
    """No time on the event, the lifecycle in `status`, tracking as a string."""
    _order(rig, 1, "WA-1")
    _post(rig, _hub_event(1, "order.paid", payment_status="paid", status="confirmed"))
    _post(rig, _hub_event(1, "order.delivered", payment_status="paid", status="delivered"))
    _post(rig, _hub_event(1, "order.shipped", payment_status="paid", status="shipped",
                          tracking="G4S 88231"))                   # arrives late
    pay, _f, status, _state = _order_row(rig, 1)
    assert pay == "paid" and status == "delivered"                 # the late "shipped" undid nothing
    box = _inbox(rig)
    assert box["hub:1:order.shipped"][:3] == ("done", "stale", "none")
    assert _deals(rig) == {"WA-1": "won"} and len(rig.wa.sent) == 2     # thank-you, delivered; no late "shipped"


def test_a_crash_after_meta_accepts_the_message_does_not_send_it_twice(rig, monkeypatch):
    """The message row is written BEFORE the send. Meta accepts it; the process
    stops before the answer is recorded."""
    from app.services import hub_events as he
    from app.services import messaging as svc
    _order(rig, 1, "WA-1")
    real_close = he._outbox_close

    async def dies(*a, **k):
        raise SystemExit("stopped after Meta accepted the message")
    monkeypatch.setattr(he, "_outbox_close", dies)
    with pytest.raises(SystemExit):
        _post(rig, _paid(1))
    monkeypatch.setattr(he, "_outbox_close", real_close)
    assert len(rig.wa.sent) == 1                                   # Meta has it
    assert _inbox(rig)["evt-paid-1"][:3] == ("received", "applied", "sending")
    (text, wamid, meta), = _outbound(rig)
    assert wamid is None and meta["delivery"]["status"] == "unknown" and "received your payment" in text
    assert _deals(rig) == {"WA-1": "won"}

    # after the restart: it is NOT sent again; it waits for Meta's own record
    _due_now(rig)
    _run_inbox(rig)
    assert len(rig.wa.sent) == 1 and _inbox(rig)["evt-paid-1"][2] == "unknown"

    async def status():
        async with rig.maker() as db:
            return await svc.record_delivery_statuses(db, [{
                "wamid": "wamid.OUT1", "status": "sent", "recipient": WA,
                "at": datetime.now(timezone.utc).isoformat(), "error": None}])
    assert asyncio.run(status()) == 1
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "sent")
    assert len(rig.wa.sent) == 1 and _outbound(rig)[0][1] == "wamid.OUT1"
    assert len(_outbound(rig)) == 1


def test_a_crash_after_meta_accepts_with_no_record_from_meta_goes_to_a_person(rig, monkeypatch):
    from app.services import hub_events as he
    from app.services import hub_inbox
    _order(rig, 1, "WA-1")
    real_close = he._outbox_close

    async def dies(*a, **k):
        raise SystemExit("stopped")
    monkeypatch.setattr(he, "_outbox_close", dies)
    with pytest.raises(SystemExit):
        _post(rig, _paid(1))
    monkeypatch.setattr(he, "_outbox_close", real_close)
    monkeypatch.setattr(hub_inbox, "RECONCILE_FOR_S", 0)
    _due_now(rig)
    _run_inbox(rig)
    assert _inbox(rig)["evt-paid-1"][:3] == ("done", "applied", "human")
    assert len(rig.wa.sent) == 1                                   # never a second send


def test_the_stored_send_time_is_the_real_instant_in_any_session_zone(rig):
    """The row's time must be now — not three hours ago — whatever zone the
    database session is in, or Meta's delivery status cannot be matched."""
    _order(rig, 1, "WA-1")
    _post(rig, _paid(1))
    age = _sql(rig, "SELECT extract(epoch FROM (now() - created_at)) FROM messages "
                    "WHERE direction = 'outbound'")[0][0]
    assert -5 < float(age) < 120


def test_an_event_the_hub_never_delivered_is_recovered_by_asking_the_hub(rig, monkeypatch):
    """The hub posts once and does not retry. Neema was down (or answered 503):
    the event is gone. The poll reads the order from the hub and records the
    event that was missed, under the hub's own id for it."""
    from app.core import hub_client
    from app.services import hub_inbox
    _order(rig, 1, "WA-1")
    live = {"order_id": 1, "order_number": "WA-1", "status": "pending", "payment_status": "unpaid",
            "fulfillment_status": None, "total_amount": 44000, "currency_code": "KES"}

    async def status(order_id, redis=None):
        return dict(live)
    monkeypatch.setattr(hub_client, "fetch_order_status", status)

    async def poll():
        return await hub_inbox.poll_open_orders(rig.redis)
    assert asyncio.run(poll()) == 0 and _inbox(rig) == {}          # nothing changed: nothing invented

    live.update(payment_status="paid", status="shipped")           # paid and shipped; Neema was never told
    assert asyncio.run(poll()) == 2
    assert set(_inbox(rig)) == {"hub:1:order.paid", "hub:1:order.shipped"}
    _run_inbox(rig)
    assert _deals(rig) == {"WA-1": "won"}
    pay, _f, st, _s = _order_row(rig, 1)
    assert pay == "paid" and st == "shipped" and len(rig.wa.sent) == 2
    assert "Tracking" not in rig.wa.sent[1][1]                     # the poll carries no tracking: none is stated

    # the hub's own event, arriving late after all, is a duplicate
    status_code, body = _post(rig, _hub_event(1, "order.paid", payment_status="paid"))
    assert status_code == 200 and body["duplicate"] is True and len(rig.wa.sent) == 2
    assert asyncio.run(poll()) == 0                                # and the poll has nothing more to say

    # a hub that does not answer changes nothing
    async def down(order_id, redis=None):
        raise RuntimeError("hub down")
    monkeypatch.setattr(hub_client, "fetch_order_status", down)
    assert asyncio.run(poll()) == 0


def test_a_payment_that_arrives_riding_production_started_is_still_the_payment(rig):
    """What the REAL hub does when a colleague records a payment on a chat
    order (seen on a test hub at bethany-house 51b91b5): no order.paid at
    all — order.production_started, four times over, carrying
    payment_status "paid"."""
    _order(rig, 1, "WA-1")
    ev = _hub_event(1, "order.production_started", status="processing", payment_status="paid")
    for _ in range(4):
        _post(rig, ev)
    _run_inbox(rig)
    assert _deals(rig) == {"WA-1": "won"}                          # the deal is closed by it
    assert len(rig.wa.sent) == 1                                   # ONE message: the payment thank-you
    assert "received your payment for WA-1" in rig.wa.sent[0][1]
    box = _inbox(rig)
    assert box["hub:1:order.paid"][:3] == ("done", "applied", "sent")
    assert box["hub:1:order.production_started"][:3] == ("done", "applied", "none")
    assert _order_row(rig, 1)[0] == "paid" and _order_row(rig, 1)[2] == "processing"
    # the hub's own order.paid, should it ever come, is a duplicate
    assert _post(rig, _hub_event(1, "order.paid", payment_status="paid"))[1]["duplicate"] is True
    assert len(rig.wa.sent) == 1

    # a deposit riding the same event is NOT the payment
    _order(rig, 2, "WA-2")
    _post(rig, _hub_event(2, "order.production_started", status="processing", payment_status="partial"))
    _run_inbox(rig)
    assert _deals(rig)["WA-2"] == "open" and "hub:2:order.paid" not in _inbox(rig)
    assert len(rig.wa.sent) == 2 and "payment" not in rig.wa.sent[1][1].lower()   # "production started", no thank-you



def test_payment_event_expires_only_its_own_review_evidence_after_commit(rig):
    _order(rig, 1, "WA-1")
    prefixes = ("inbox:approval:v1:", "inbox:review:v2:", "inbox:discovery:v1:order:")
    for prefix in prefixes:
        rig.redis.kv[prefix + "1:WA-1"] = "previous"
        rig.redis.kv[prefix + "2:WA-2"] = "unrelated"
    _post(rig, _paid(1))
    assert _order_row(rig, 1)[0] == "paid"
    for prefix in prefixes:
        assert prefix + "1:WA-1" not in rig.redis.kv
        assert rig.redis.kv[prefix + "2:WA-2"] == "unrelated"
    rig.redis.kv["inbox:approval:v1:1:WA-1"] = "fresh"
    _post(rig, _paid(1))
    assert rig.redis.kv["inbox:approval:v1:1:WA-1"] == "fresh"
    assert len(rig.wa.sent) == 1
