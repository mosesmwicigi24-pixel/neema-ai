"""Shared test set-up."""
import pytest


@pytest.fixture(autouse=True)
def _no_hub_rates_carried_between_tests():
    """What a process remembers of the hub's catalogue (its currency rates,
    services/fx; its prices for the instruction examples,
    agent/prompt_prices) must not travel from one test to the next: a test
    that reads a catalogue would change what a later test's fallback is."""
    from app.agent import prompt_prices
    from app.services import fx
    fx._HUB_PER.update(rates={}, mark=None)
    prompt_prices._PRICES.update(by_slug={}, mark=None)
    yield
    fx._HUB_PER.update(rates={}, mark=None)
    prompt_prices._PRICES.update(by_slug={}, mark=None)


@pytest.fixture(autouse=True)
def _safeguards_as_the_older_tests_were_written(monkeypatch):
    """The safeguards the owner switched on (2026-11-23) change what a reply
    and an order step do: a line is added to a first greeting, an order step
    without the customer's yes is refused, a second deferral gets a line.
    Hundreds of older tests pin the behaviour BEFORE those switches and are
    about other things, so the suite runs with them off; the switched-on
    behaviour, and the deployed defaults themselves, are tested where they
    are named (tests/test_policy_layer.py, tests/test_safeguards_on.py)."""
    from app.core.config import settings
    for name, value in (("policy_mode", "shadow"), ("policy_guards_active", False),
                        ("official_numbers_by_code", False), ("offer_price_after_grant", False),
                        ("second_deferral_line", False)):
        monkeypatch.setattr(settings, name, value, raising=False)
    yield


class MemoryCheckoutStore:
    """services/checkout's storage, in memory — for the order tool's tests
    that run on fake sessions. Same rules as the Postgres one: one open
    attempt per thread, one holder of the lease."""

    def __init__(self):
        self.rows: dict = {}
        self.inbound_at = None          # when the customer last wrote
        self.order_rows: dict = {}      # hub order id -> order record id
        self.country = None             # where the buyer's own record places them
        self.shown, self.words_since_shown = False, []

    async def open_pending(self, db, channel, key):
        return next((dict(r) for r in self.rows.values()
                     if (r["channel"], r["store_key"], r["state"]) == (channel, key, "pending")), None)

    async def last_placed(self, db, channel, key, fp=None):
        rows = [r for r in self.rows.values()
                if (r["channel"], r["store_key"], r["state"]) == (channel, key, "placed")
                and (fp is None or r["fingerprint"] == fp)]
        rows.sort(key=lambda r: r["completed_at"], reverse=True)
        return dict(rows[0]) if rows else None

    async def create(self, db, **fields):
        import uuid
        from app.services import checkout
        if await self.open_pending(db, fields["channel"], fields["store_key"]):
            raise checkout.Conflict()
        row = {"id": uuid.uuid4(), "state": "pending", "tries": 0, "result": None, "review": None,
               "hub_order_id": None, "hub_order_number": None, "last_error": None,
               "lease_until": None, "completed_at": None, "created_at": checkout.now(), **fields}
        self.rows[row["id"]] = row
        return dict(row)

    async def get(self, db, attempt_id):
        r = self.rows.get(attempt_id)
        return dict(r) if r else None

    async def lease(self, db, attempt_id, seconds=75.0):
        from datetime import timedelta
        from app.services import checkout
        r = self.rows.get(attempt_id)
        t = checkout.now()
        if r is None or r["state"] != "pending" or (r["lease_until"] and r["lease_until"] >= t):
            return False
        r["lease_until"] = t + timedelta(seconds=seconds)
        r["tries"] += 1
        return True

    async def save(self, db, attempt_id, **fields):
        self.rows[attempt_id].update(fields)

    async def latest_inbound_at(self, db, channel, key):
        return self.inbound_at

    async def order_row_id(self, db, hub_order_id):
        return self.order_rows.get(hub_order_id)

    async def buyer_country(self, db, person_id):
        return self.country                 # None = nothing on record: the number's country is used

    async def said_after_shown(self, db, channel, key, since, figures):
        return self.shown, list(self.words_since_shown)


@pytest.fixture(autouse=True)
def checkout_store(request, monkeypatch):
    """Checkout attempts are kept in memory unless the test runs on a real
    database (`fresh_db`), where the Postgres store is the thing under test."""
    from app.services import checkout
    monkeypatch.setattr(checkout, "RETRY_PAUSE_S", 0.0)
    monkeypatch.setattr(checkout, "POLL_S", 0.01)
    if "fresh_db" in request.fixturenames:
        yield checkout.store()
        return
    mem = MemoryCheckoutStore()
    monkeypatch.setattr(checkout, "_store", mem)
    yield mem
