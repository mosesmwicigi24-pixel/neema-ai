"""MoneyGram / Western Union: the owner's instructions, sent by code once the
customer chooses either and an order is placed (owner, 2026-12-07)."""
import asyncio
import types

import pytest

import app.main  # noqa: F401
from app.services import transfer_details as td


@pytest.mark.parametrize("text,rail", [
    ("I'll pay by Western Union", "Western Union"),
    ("Can I send it through MoneyGram?", "MoneyGram"),
    ("money gram is fine", "MoneyGram"),
    ("westernunion ok", "Western Union"),
    ("Nitalipa kupitia Western Union", "Western Union"),
    ("Je vais payer par Western Union", "Western Union"),
    ("I don't have Western Union, can I use Mukuru?", None),
    ("sina MoneyGram hapa", None),
    ("Mukuru please", None),
    ("How much is the cassock?", None),
])
def test_chosen_rail(text, rail):
    assert td.chosen_rail(text) == rail


@pytest.mark.parametrize("text,ref", [
    ("Sent! MTCN 123 456 7890", "1234567890"),
    ("I have paid, reference 12345678", "12345678"),
    ("Nimetuma, 9876543210", "9876543210"),
    ("My number is 0712345678", None),          # no payment words: a phone, not a reference
    ("Paid 150 dollars", None),
])
def test_reference_in(text, ref):
    assert td.reference_in(text) == ref


def test_the_message_is_the_owners_words_with_the_order_number():
    wa = td.compose("BH-1042", "whatsapp")
    assert wa.startswith("Your Bethany House order number is #BH-1042.")
    assert "*Recipient:* Moses Mwicigi Nganga" in wa and "**" not in wa
    assert "+254 727 891 989" in wa and "Mobile Wallet → M‑PESA" in wa and "Cash Pickup" in wa
    assert "MTCN" in wa and wa.rstrip().endswith("Thank you for choosing Bethany House!")
    ms = td.compose("BH-1042", "messenger")
    assert "*" not in ms and "Recipient: Moses Mwicigi Nganga" in ms


class _Redis:
    def __init__(self):
        self.kv = {}

    async def set(self, k, v, nx=False, ex=None):
        if nx and k in self.kv:
            return False
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)

    async def publish(self, *a):
        pass


def _order(ccy="USD", paid="unpaid"):
    return types.SimpleNamespace(id="o1", hub_order_number="BH-1042", hub_currency=ccy, currency=ccy,
                                 hub_payment_status=None, payment_status=paid)


def _wire(monkeypatch, order):
    notes = []

    async def _open(db, channel, key):
        return object(), order
    monkeypatch.setattr(td, "_open_order", _open)

    async def _note(db, redis, conv, text, title):
        notes.append(text)
    monkeypatch.setattr(td, "_team_note", _note)
    sent, saved = [], []

    async def send(t):
        sent.append(t)
        return "wamid.1"

    async def save(t, wid):
        saved.append((t, wid))
    return sent, saved, notes, send, save


def _run(redis, text, send, save, channel="whatsapp"):
    return asyncio.run(td.after_reply(None, redis, channel, "254700000000", text, send=send, save=save))


def test_choosing_western_union_after_an_order_sends_the_details_once(monkeypatch):
    sent, saved, notes, send, save = _wire(monkeypatch, _order())
    r = _Redis()
    assert _run(r, "I'll pay by Western Union", send, save) == "sent"
    assert len(sent) == 1 and "#BH-1042" in sent[0] and saved == [(sent[0], "wamid.1")]
    assert "Western Union payment details sent for order #BH-1042" in notes[0]
    assert _run(r, "ok western union then", send, save) is None        # once per order
    assert len(sent) == 1


def test_no_order_means_no_details(monkeypatch):
    sent, _, _, send, save = _wire(monkeypatch, None)
    assert _run(_Redis(), "I'll pay by MoneyGram", send, save) is None and sent == []


def test_a_public_comment_never_carries_payment_details(monkeypatch):
    sent, _, _, send, save = _wire(monkeypatch, _order())
    assert _run(_Redis(), "western union", send, save, channel="facebook") is None and sent == []


def test_only_unpaid_orders_outside_kes_are_open_for_a_transfer():
    import inspect
    src = inspect.getsource(td._open_order)
    assert 'ccy != "KES" and not paid' in src


def test_the_reference_after_the_details_tells_the_team_once(monkeypatch):
    sent, _, notes, send, save = _wire(monkeypatch, _order())
    r = _Redis()
    _run(r, "MoneyGram please", send, save)
    assert _run(r, "Sent! MTCN 123 456 7890", send, save) == "reference"
    assert "1234567890" in notes[-1] and "NOT told them the money arrived" in notes[-1]
    assert _run(r, "Sent! MTCN 123 456 7890", send, save) is None        # once per reference


def test_a_failed_send_can_be_retried(monkeypatch):
    _, _, _, _, save = _wire(monkeypatch, _order())
    r = _Redis()

    async def boom(t):
        raise RuntimeError("provider down")
    assert _run(r, "western union", boom, save) is None
    assert "xfer:sent:o1" not in r.kv


def test_the_prompt_tells_her_the_details_follow_and_never_to_type_them():
    from app.agent import prompt
    src = open(prompt.__file__).read()
    assert "SENT AUTOMATICALLY" in src and "type a recipient name" in src
    assert "Bank transfer and any other transfer service (a colleague gives the" in src
