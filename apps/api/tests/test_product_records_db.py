"""Durable product and campaign records on real Postgres (owner, 2026-12-14).

A reel staff registered once answers a post, a link, a VID reference or a
copy of the file, with TODAY's terms and no model. Generated fixtures only:
no customer media, no paid inference (every provider is stubbed to fail the
test if it is called).
"""
import asyncio
import json
import types
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.models.product_record import CustomerQuote, PaidReadBudget, PaidReadJob, VideoMatchCandidate
from app.models.video_record import VideoRecord
from app.services import (campaign_book as cb, paid_reads, product_records as pr, record_registry as reg,
                          video_library as lib, video_notes as vn)
from tests import test_calls_db as _calls, test_security_db as _security

pytestmark = _calls.pytestmark
fresh_db = _security.fresh_db

NOW = datetime.now(timezone.utc)


class Redis:
    """get / set (ex, nx) / incr / delete / publish — what these paths use."""

    def __init__(self):
        self.kv: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return None
        self.kv[k] = v if isinstance(v, (bytes, str)) else str(v)
        return True

    async def setex(self, k, ttl, v):
        self.kv[k] = v

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k) or 0) + 1)
        return int(self.kv[k])

    async def delete(self, *ks):
        for k in ks:
            self.kv.pop(k, None)

    async def publish(self, *a):
        return 0

    def expire_all(self):
        """Every cached entry gone (a year later, a restart) — the generation stays."""
        self.kv = {k: v for k, v in self.kv.items() if k == pr.GEN_KEY}


def _catalog(*, silver_kes=12000.0, gold_kes=14000.0, gold_stock=True):
    tray = {"hub_product_id": 77, "slug": "communion-tray", "sku": "TRAY", "name": "Communion Tray",
            "category": "Communion", "price": silver_kes, "prices": {"KES": silver_kes, "USD": 95.0},
            "in_stock": True, "description": "Stainless tray with lid", "aliases": [],
            "variants": [
                {"variant_id": 701, "sku": "TRAY-SILVER-L", "name": "Silver / Large",
                 "prices": {"KES": silver_kes, "USD": 95.0}, "in_stock": True},
                {"variant_id": 702, "sku": "TRAY-GOLD-L", "name": "Gold / Large",
                 "prices": {"KES": gold_kes, "USD": 110.0}, "in_stock": gold_stock}]}
    chalice = {"hub_product_id": 88, "slug": "brass-chalice", "sku": "CHALICE", "name": "Brass Chalice",
               "category": "Communion", "price": 6500.0, "prices": {"KES": 6500.0, "USD": 50.0},
               "in_stock": True, "aliases": [], "variants": []}
    return [tray, chalice]


@pytest.fixture
def world(fresh_db, monkeypatch):
    """The fresh database behind every session the services open, a fake
    redis, a catalogue we control, and providers that must never be called."""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool
    import app.database as database
    from app.services import market, messaging, transcribe

    import sqlalchemy as sa
    eng = sa.create_engine(fresh_db)          # the database is shared by the module: start clean
    with eng.begin() as c:
        c.execute(sa.text("TRUNCATE video_library, sales_campaigns, customer_quotes, record_revisions, "
                          "paid_read_jobs, paid_read_budget, messages, app_settings CASCADE"))
    eng.dispose()
    engine = create_async_engine(fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://"),
                                 poolclass=NullPool)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", maker)
    monkeypatch.setattr(settings, "product_records", True)
    monkeypatch.setattr(settings, "video_lookalike_match", False)
    monkeypatch.setattr(settings, "video_reading", True)
    state = types.SimpleNamespace(catalog=_catalog(), paid=[], maker=maker, redis=Redis())

    async def catalog_items(db, redis):
        return state.catalog
    monkeypatch.setattr(messaging, "catalog_items", catalog_items)

    async def customer_market(db, channel, key):
        return ("KES", {"country_iso": "KE"}) if str(key).startswith("254") else ("USD", {})
    monkeypatch.setattr(market, "customer_market", customer_market)

    async def no_listen(*a, **kw):
        state.paid.append("transcribe")
        raise AssertionError("a paid listen was made")

    async def no_describe(*a, **kw):
        state.paid.append("describe")
        raise AssertionError("a paid description was made")
    monkeypatch.setattr(transcribe, "transcribe_file", no_listen)
    monkeypatch.setattr(vn, "describe", no_describe)
    yield state
    asyncio.run(engine.dispose())


def run(coro):
    return asyncio.run(coro)


async def _reel(w, sha: str, products: list[dict], *, desc="A silver communion tray turned on a purple cloth"):
    async with w.maker() as db:
        v = await reg.register_file(db, w.redis, sha256=sha, title="reel", actor="Ann")
        await reg.set_links(db, w.redis, v, products, catalog=w.catalog, actor="Ann")
        await reg.approve(db, w.redis, v, description=desc, actor="Ann")
        return v.code


async def _publish(w, code: str, **body):
    async with w.maker() as db:
        v = await reg.video_by_code(db, code)
        pub = await reg.add_publication(db, w.redis, v, body, actor="Ann")
        return str(pub.id)


async def _campaign(w, **body):
    async with w.maker() as db:
        c = await reg.save_campaign(db, w.redis, body, actor="Owner")
        c = await reg.approve_campaign(db, w.redis, c, actor="Owner")
        return str(c.id)


async def _terms(w, *, payment=("M-Pesa", True)):
    async with w.maker() as db:
        await reg.set_business_terms(db, w.redis, {
            "payment_methods": [{"name": payment[0], "active": payment[1], "markets": ["KE"]},
                                {"name": "Card", "active": True}],
            "delivery": [{"markets": ["KE"], "terms": "Nairobi delivery KES 300, 1-2 days"},
                         {"terms": "DHL worldwide, quoted at checkout"}]}, actor="Owner")


SILVER = {"product": "Communion Tray", "variant_sku": "TRAY-SILVER-L", "includes": "tray, lid and a cloth cover"}
GOLD = {"product": "Communion Tray", "variant_sku": "TRAY-GOLD-L"}
SHA1, SHA2, SHA3, SHA4 = "1a" * 32, "2b" * 32, "3c" * 32, "4d" * 32
KE = "whatsapp:254700000001"


# ── 1. two reels, one variant ────────────────────────────────────────────────

def test_two_different_reels_for_the_silver_tray_reuse_the_same_variant(world):
    async def go():
        a = await _reel(world, SHA1, [SILVER])
        b = await _reel(world, SHA2, [{"product": "communion-tray", "variant_sku": "TRAY-SILVER-L"}],
                        desc="The silver tray beside a chalice, close up on the lid")
        ra, rb = await pr.lookup(world.redis, sha256=SHA1), await pr.lookup(world.redis, sha256=SHA2)
        assert a != b and ra["code"] == a and rb["code"] == b
        assert [p["variant_sku"] for p in ra["products"]] == [p["variant_sku"] for p in rb["products"]] \
            == ["TRAY-SILVER-L"]
        assert ra["products"][0]["hub_product_id"] == rb["products"][0]["hub_product_id"] == "77"
        # a product with variants is never linked without its exact variant
        async with world.maker() as db:
            v = await reg.video_by_code(db, b)
            with pytest.raises(reg.RecordError) as e:
                await reg.set_links(db, world.redis, v, [{"product": "Communion Tray"}],
                                    catalog=world.catalog, actor="Ann")
            assert e.value.status == 409 and {x["sku"] for x in e.value.extra["variants"]} == \
                {"TRAY-SILVER-L", "TRAY-GOLD-L"}
    run(go())


# ── 2. one file, two campaigns ───────────────────────────────────────────────

def test_the_same_file_under_two_campaigns_gets_each_publications_offer(world):
    async def go():
        await _terms(world)
        code = await _reel(world, SHA1, [SILVER])
        ten = await _campaign(world, name="Advent 10", offer={"percent": 10}, scope="variants",
                              variant_skus=["TRAY-SILVER-L"], starts_at=(NOW - timedelta(days=1)).isoformat(),
                              ends_at=(NOW + timedelta(days=5)).isoformat(), priority=1)
        ship = await _campaign(world, name="Free delivery week", offer={"free_delivery": True},
                               scope="all", starts_at=(NOW - timedelta(days=1)).isoformat(),
                               ends_at=(NOW + timedelta(days=5)).isoformat(), priority=0)
        await _publish(world, code, platform="facebook", post_id="111_222", campaign_id=ten,
                       url="https://www.facebook.com/reel/222333444/", caption="Advent: 10% off! KES 9,999")
        await _publish(world, code, platform="instagram", post_id="IG1", campaign_id=ship,
                       url="https://www.instagram.com/reel/AbC_123/", caption="Free delivery this week")
        fb = await pr.lookup(world.redis, post=("facebook", "111_222"))
        ig = await pr.lookup(world.redis, url="https://instagram.com/reel/AbC_123/?igsh=xyz")
        assert fb["code"] == ig["code"] == code
        assert fb["products"] == ig["products"]                      # the same product …
        fb_note = await pr.context(world.redis, fb, owner=KE, channel="whatsapp", question="how much?")
        ig_note = await pr.context(world.redis, ig, owner=KE, channel="whatsapp", question="how much?")
        assert "Advent 10 offer (10% off" in fb_note and "KES 10,800" in fb_note    # … each post's offer
        assert "Free delivery under the Free delivery week offer" in ig_note and "Advent" not in ig_note
        # the caption's price is history, never today's
        assert "KES 9,999" in fb_note and "HISTORY" in fb_note
        # the file alone has no post: the ONE offer that applies, by the overlap rule
        file_only = await pr.context(world.redis, await pr.lookup(world.redis, sha256=SHA1), owner=KE,
                                     channel="whatsapp")
        assert "Advent 10 offer" in file_only and "Free delivery week" not in file_only
        # the post's campaign ended: it is not offered; an independently
        # applicable campaign still is
        async with world.maker() as db:
            from app.models.product_record import SalesCampaign
            await reg.end_campaign(db, world.redis, await db.get(SalesCampaign, __import__("uuid").UUID(ten)),
                                   actor="Owner")
        fb_note = await pr.context(world.redis, await pr.lookup(world.redis, post=("facebook", "111_222")),
                                   owner=KE, channel="whatsapp")
        assert "Advent 10 offer" not in fb_note and "does not apply now (ended)" in fb_note
        assert "Free delivery under the Free delivery week offer" in fb_note
    run(go())


# ── 3. a year later, nothing paid ────────────────────────────────────────────

def test_a_year_old_post_url_vid_and_exact_copy_resolve_after_the_cache_with_nothing_paid(world, tmp_path,
                                                                                         monkeypatch):
    import app.routers.media as media
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    clip = tmp_path / "reel.mp4"
    clip.write_bytes(b"our own reel, the file itself")
    from app.services import transcribe
    sha = transcribe.file_hash(str(clip))

    async def go():
        code = await _reel(world, sha, [SILVER])
        await _publish(world, code, platform="facebook", post_id="555_666",
                       url="https://www.facebook.com/reel/987654321/",
                       published_at=(NOW - timedelta(days=380)).isoformat(), caption="New trays")
        async with world.maker() as db:            # a year on the shelf
            v = await reg.video_by_code(db, code)
            v.created_at -= timedelta(days=400)
            await db.commit()
        world.redis.expire_all()
        world.redis = Redis()                       # and every cache gone with it
        by_url = await pr.lookup(world.redis, url="https://m.facebook.com/reel/987654321?mibextid=abc")
        by_vid = await pr.lookup(world.redis, code=code.lower())
        by_post = await pr.lookup(world.redis, post=("facebook", "555_666"))
        read = await vn.read_file(str(clip), world.redis, channel="whatsapp")
        assert by_url["code"] == by_vid["code"] == by_post["code"] == read["code"] == code
        assert read["known"] == "record" and read["record"]["products"][0]["variant_sku"] == "TRAY-SILVER-L"
        assert world.paid == []                     # no listen, no description
        async with world.maker() as db:
            assert (await db.execute(select(func.count()).select_from(PaidReadJob))).scalar() == 0
        # the turn reads the record and today's terms; no picture is sent to a model
        mid = __import__("uuid").uuid4()
        await vn._put(world.redis, mid, {**read, "owner": KE})
        text, media_ = await vn.resolve(vn.token(mid), None, channel="whatsapp", key="254700000001",
                                        redis=world.redis)
        assert media_ is None and "OUR VERIFIED RECORD" in text and "Today's Hub price: KES 12,000" in text
    run(go())


# ── 4. today's terms, everywhere at once ─────────────────────────────────────

def test_price_change_expired_free_delivery_and_withdrawn_payment_reach_every_linked_reel(world):
    async def go():
        await _terms(world)
        a = await _reel(world, SHA1, [SILVER])
        b = await _reel(world, SHA2, [SILVER], desc="Another angle of the silver tray")
        ship = await _campaign(world, name="Free delivery", offer={"free_delivery": True}, scope="variants",
                               variant_skus=["TRAY-SILVER-L"], starts_at=(NOW - timedelta(days=3)).isoformat(),
                               ends_at=(NOW + timedelta(hours=1)).isoformat())

        async def notes():
            return [await pr.context(world.redis, await pr.lookup(world.redis, code=c), owner=KE,
                                     channel="whatsapp") for c in (a, b)]
        before = await notes()
        assert all("KES 12,000" in n and "Free delivery under" in n and "M-Pesa" in n for n in before)
        world.catalog = _catalog(silver_kes=13500.0)                  # the Hub price changes
        async with world.maker() as db:                               # the offer ends
            from app.models.product_record import SalesCampaign
            await reg.end_campaign(db, world.redis, await db.get(SalesCampaign, __import__("uuid").UUID(ship)),
                                   actor="Owner")
        await _terms(world, payment=("M-Pesa", False))                # M-Pesa withdrawn
        after = await notes()
        for n in after:
            assert "KES 13,500" in n and "KES 12,000" not in n
            assert "Free delivery under" not in n and "Nairobi delivery KES 300" in n
            assert "M-Pesa" not in n and "Payment we accept: Card." in n
        # a campaign whose end has passed is not offered even if never "ended"
        c = {"status": "approved", "starts_at": (NOW - timedelta(days=9)).isoformat(),
             "ends_at": (NOW - timedelta(seconds=1)).isoformat(), "scope": "all", "ended_at": None}
        assert cb.why_not(c, {"sku": "TRAY"}, market="KE", channel="whatsapp", now=NOW) == "expired"
    run(go())


# ── 5. a confirmed quote survives ────────────────────────────────────────────

def test_a_returning_customers_confirmed_quote_survives_the_campaign_and_the_price(world):
    async def go():
        await _terms(world)
        code = await _reel(world, SHA1, [SILVER])
        cid = await _campaign(world, name="Advent 10", offer={"percent": 10}, scope="variants",
                              variant_skus=["TRAY-SILVER-L"], starts_at=(NOW - timedelta(days=1)).isoformat(),
                              ends_at=(NOW + timedelta(days=1)).isoformat())
        # Neema's code-verified quote, as runtime records it after sending
        n = await reg.record_sent_quote(KE, [{"name": "Communion Tray (Silver / Large)", "price": 10800,
                                              "currency": "KES", "quantity": 1, "sku": "TRAY-SILVER-L",
                                              "product_id": 77}])
        assert n == 1
        async with world.maker() as db:
            from app.models.product_record import SalesCampaign
            await reg.end_campaign(db, world.redis, await db.get(SalesCampaign, __import__("uuid").UUID(cid)),
                                   actor="Owner")
        world.catalog = _catalog(silver_kes=15000.0)
        note = await pr.context(world.redis, await pr.lookup(world.redis, code=code), owner=KE,
                                channel="whatsapp", question="is the price still the same?")
        assert "ALREADY QUOTED to this customer" in note and "KES 10,800" in note
        assert "honour this exact quote" in note and "Today's Hub price: KES 15,000" in note
        # another customer has no such quote
        other = await pr.context(world.redis, await pr.lookup(world.redis, code=code),
                                 owner="whatsapp:254711111111", channel="whatsapp")
        assert "ALREADY QUOTED" not in other
        # a staff-confirmed quote keeps included items, shipping terms and its stated validity
        async with world.maker() as db:
            await reg.record_quote(db, owner=KE, product="Communion Tray", sku="TRAY-SILVER-L", amount="11000.00",
                                   currency="KES", included="tray, lid, cover", shipping_terms="free in Nairobi",
                                   valid_until=NOW + timedelta(days=7), source="staff", actor="Ann")
            await db.commit()
        note = await pr.context(world.redis, await pr.lookup(world.redis, code=code), owner=KE, channel="whatsapp")
        assert "KES 11,000" in note and "including tray, lid, cover" in note and "shipping: free in Nairobi" in note
        async with world.maker() as db:
            q = (await db.execute(select(CustomerQuote).where(CustomerQuote.source == "staff"))).scalar_one()
            assert q.amount == Decimal("11000.00") and q.currency == "KES"
    run(go())


# ── 6. look-alikes, a dubbed copy, several products ──────────────────────────

def _sheet(seed: int) -> bytes:
    from tests.test_video_library_db import _sheet as s
    return s(seed)


def test_lookalikes_dubbed_copies_and_multi_product_reels_never_price_the_wrong_variant(world):
    async def go():
        await _terms(world)
        silver = await _reel(world, SHA1, [SILVER])
        gold = await _reel(world, SHA2, [GOLD], desc="A gold communion tray on the same purple cloth")
        # the silver reel's look, re-encoded by an app: another file, not a verified record
        jpeg = _sheet(3)
        fp = lib.fingerprint(jpeg, 4)
        async with world.maker() as db:
            root = await reg.video_by_code(db, silver)
            root.fingerprint, root.frames, root.duration_s = fp, 4, 12.0
            await db.commit()
            copy = await lib.save(db, sha256=SHA3, read={"status": "done", "frames": 4, "seconds": 12.0,
                                                          "has_audio": True, "speech": "dubbed words",
                                                          "description": ""},
                                  sheet_jpeg=None, fp=fp, channel="whatsapp", same_as=root)
            await db.commit()
            db.add(VideoMatchCandidate(video_id=copy.id, candidate_id=root.id, method="look", status="pending",
                                       created_at=NOW))
            await db.commit()
        assert await pr.lookup(world.redis, sha256=SHA3) is None      # a look never establishes a variant
        # the dubbed copy keeps its OWN words, never the reel's soundtrack
        own = await vn._known_file(SHA3)
        assert own["speech"] == "dubbed words"
        # staff accept the candidate: the exact file now resolves to the reel's products
        async with world.maker() as db:
            cand = (await db.execute(select(VideoMatchCandidate))).scalar_one()
            await reg.review_candidate(db, world.redis, cand, accept=True, actor="Ann")
        accepted = await pr.lookup(world.redis, sha256=SHA3)
        assert accepted["code"] == silver and accepted["products"][0]["variant_sku"] == "TRAY-SILVER-L"
        # "the gold one?" under the silver reel: flagged, the gold is not priced from it
        note = await pr.context(world.redis, accepted, owner=KE, channel="whatsapp",
                                question="how much is the gold one?")
        assert "CHECK: they mention gold, but this reel shows the silver one" in note
        assert "KES 14,000" not in note
        assert (await pr.lookup(world.redis, code=gold))["products"][0]["variant_sku"] == "TRAY-GOLD-L"
        # several products, a question that names none: ask, price nothing
        multi = await _reel(world, SHA4, [{**SILVER, "start_s": 0, "end_s": 6},
                                          {"product": "Brass Chalice", "start_s": 6, "end_s": 12}],
                            desc="A silver tray, then a brass chalice")
        rec = await pr.lookup(world.redis, code=multi)
        vague = await pr.context(world.redis, rec, owner=KE, channel="whatsapp", question="price please")
        assert "SEVERAL products" in vague and "ask which item they mean" in vague
        assert "Today's Hub price" not in vague
        named = await pr.context(world.redis, rec, owner=KE, channel="whatsapp", question="how much is the chalice")
        assert "Today's Hub price: KES 6,500" in named and "KES 12,000" not in named
        # a comment under a multi-product reel gets no single identity to price
        from app.agent import runtime
        pid = await _publish(world, multi, platform="facebook", post_id="9_9")
        assert pid and (await runtime._recall_post_product(world.redis, "facebook", "9_9")).get("name") is None
    run(go())


# ── 7. one paid job, limits held ─────────────────────────────────────────────

def test_concurrent_reads_share_one_job_and_restarts_retries_and_budgets_hold_the_limit(world, monkeypatch):
    monkeypatch.setattr(settings, "video_read_cost_usd", 0.02)
    monkeypatch.setattr(settings, "video_read_daily_cap", 2)          # 0.04 a day
    monkeypatch.setattr(settings, "video_read_budget_usd", 0.0)
    monkeypatch.setattr(settings, "video_read_lease_seconds", 120)
    monkeypatch.setattr(settings, "video_read_max_attempts", 2)

    async def claim(sha, now=None):
        async with world.maker() as db:
            return await paid_reads.claim(db, sha, now=now)

    async def budget():
        async with world.maker() as db:
            row = await db.get(PaidReadBudget, paid_reads.day_of())
            return (row.reserved_usd, row.spent_usd) if row else (Decimal(0), Decimal(0))

    async def go():
        # two forwards of one unknown clip at once: one pays, one waits
        both = await asyncio.gather(claim(SHA1), claim(SHA1))
        assert sorted(both) == ["go", "wait"]
        assert await budget() == (Decimal("0.0200"), Decimal("0"))
        # the reader dies mid-listen (restart): the step began, its outcome is unknown
        async with world.maker() as db:
            await paid_reads.begin(db, SHA1, "speech")
        later = datetime.now(timezone.utc) + timedelta(minutes=5)
        # a retry reconciles first: the begun step's money counts as SPENT …
        assert await claim(SHA1, now=later) == "go"
        async with world.maker() as db:
            job = (await db.execute(select(PaidReadJob).where(PaidReadJob.sha256 == SHA1))).scalar_one()
            assert job.steps["speech"]["state"] == "uncertain" and job.attempts == 2
        assert await budget() == (Decimal("0.0200"), Decimal("0.0200"))
        # … and the day is now full: nothing else may be paid for
        assert await claim(SHA2) == "defer"
        # the retry dies too: attempts are exhausted, nothing more is paid
        assert await claim(SHA1, now=later + timedelta(minutes=5)) == "defer"
        r, s = await budget()
        assert r + s <= Decimal("0.0400")
        # a completed read settles: reserved becomes spent; a later forward is "done"
        async with world.maker() as db:
            job = (await db.execute(select(PaidReadJob).where(PaidReadJob.sha256 == SHA1))).scalar_one()
            job.status, job.attempts = "running", 1
            await db.commit()
            await paid_reads.finish_step(db, SHA1, "speech", {"text": "hello"})
            await paid_reads.settle(db, SHA1, ok=True, paid=True)
            assert (await paid_reads.steps(db, SHA1))["speech"]["state"] == "done"
        assert await claim(SHA1) == "done"
        # a database that cannot confirm a reservation defers, never pays blind
        async def broken(*a, **kw):
            raise RuntimeError("db gone")
        monkeypatch.setattr(paid_reads, "reserve", broken)
        assert await claim(SHA3) == "defer"
        # a read that never called a provider gives its reservation back
        monkeypatch.undo()
        monkeypatch.setattr(settings, "product_records", True)
        monkeypatch.setattr(settings, "video_read_cost_usd", 0.02)
        monkeypatch.setattr(settings, "video_read_daily_cap", 10)
        assert await claim(SHA4) == "go"
        r0, s0 = await budget()
        async with world.maker() as db:
            await paid_reads.settle(db, SHA4, ok=False, paid=False)
        r1, s1 = await budget()
        assert (r1, s1) == (r0 - Decimal("0.0200"), s0)
    run(go())


def test_video_notes_concurrent_forwards_pay_once(world, tmp_path, monkeypatch):
    """Through the reader itself: two customers forward the same unknown clip
    at the same moment — one listen, one description, both answered."""
    import app.routers.media as media
    from app.services import transcribe, video_frames as vf
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "video_read_daily_cap", 10)
    monkeypatch.setattr(settings, "video_describe", True)
    monkeypatch.setattr(settings, "tier2_vision", True)
    calls = {"listen": 0, "describe": 0}

    def sheet(src, dst, *, max_seconds=60.0):
        open(dst, "wb").write(_sheet(5))
        return {"frames": 4, "seconds": 8.0, "has_audio": True}

    def sound(src, dst, *, max_seconds=60.0):
        open(dst, "wb").write(b"aac")
        return True

    async def listen(path, *, kind="voice_note", redis=None):
        calls["listen"] += 1
        await asyncio.sleep(0.3)
        return types.SimpleNamespace(ok=True, text="tunataka hizi", lang="sw", status="done")

    async def describe(path):
        calls["describe"] += 1
        return "a brass chalice", "light"
    monkeypatch.setattr(vf, "contact_sheet", sheet)
    monkeypatch.setattr(vf, "speech_track", sound)
    monkeypatch.setattr(transcribe, "transcribe_file", listen)
    monkeypatch.setattr(vn, "describe", describe)
    monkeypatch.setattr(vn, "WAIT_SECONDS", 10)
    clip = tmp_path / "fwd.mp4"
    clip.write_bytes(b"an unknown clip")

    async def go():
        a, b = await asyncio.gather(vn.read_file(str(clip), world.redis, channel="whatsapp"),
                                    vn.read_file(str(clip), world.redis, channel="messenger"))
        assert calls == {"listen": 1, "describe": 1}
        assert a["status"] == b["status"] == "done" and a["code"] == b["code"]
        assert {a["speech"], b["speech"]} == {"tunataka hizi"}
    run(go())


# ── 8. a correction reaches every path; retired and removed stay out ─────────

def test_a_staff_correction_reaches_comment_shared_link_and_inbound_paths(world, tmp_path, monkeypatch):
    import app.routers.media as media
    from app.agent import runtime
    from app.services import link_preview, transcribe
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    clip = tmp_path / "reel.mp4"
    clip.write_bytes(b"the tray reel")
    sha = transcribe.file_hash(str(clip))
    url = "https://www.facebook.com/reel/112233445566/"

    async def fetch_never(*a, **kw):
        raise AssertionError("the link was crawled")
    monkeypatch.setattr(link_preview, "resolve_facebook_link", fetch_never)

    async def paths():
        comment = await runtime._recall_post_product(world.redis, "facebook", "300_400")
        link = await link_preview.shared_link_context(f"is this available? {url}", world.redis,
                                                      owner=KE, channel="whatsapp", question="is this available?")
        inbound = await vn.read_file(str(clip), world.redis, channel="whatsapp")
        return comment, link, inbound

    async def go():
        await _terms(world)
        code = await _reel(world, sha, [SILVER])
        await _publish(world, code, platform="facebook", post_id="300_400", url=url)
        # warm every cache
        c, lk, i = await paths()
        assert c["variant_sku"] == "TRAY-SILVER-L" and c["source"] == "publisher"
        assert "Silver / Large" in lk and i["record"]["products"][0]["variant_sku"] == "TRAY-SILVER-L"
        # the correction: it was the gold tray all along
        async with world.maker() as db:
            v = await reg.video_by_code(db, code)
            await reg.set_links(db, world.redis, v, [GOLD], catalog=world.catalog, actor="Ben")
            # unapproved after a change: the record answers nobody meanwhile
            assert await pr.lookup(world.redis, code=code) is None
            await reg.approve(db, world.redis, v, description="A gold communion tray", actor="Ben")
            hist = await reg.history(db, "video", v.id)
            assert [h["action"] for h in hist][-2:] == ["verification_withdrawn", "approved"]
            assert hist[-1]["actor"] == "Ben"
        c, lk, i = await paths()
        assert c["variant_sku"] == "TRAY-GOLD-L" and "Gold / Large" in lk and "Silver" not in lk
        assert i["record"]["products"][0]["variant_sku"] == "TRAY-GOLD-L"
        # the team's quick override cannot silently fight the record
        from fastapi import HTTPException
        from app.routers.admin import set_post_product
        req = types.SimpleNamespace(app=types.SimpleNamespace(state=types.SimpleNamespace(redis=world.redis)))
        async with world.maker() as db:
            with pytest.raises(HTTPException) as e:
                await set_post_product("300_400", req, {"product": "Brass Chalice"}, db=db,
                                       agent=types.SimpleNamespace(name="Ann"))
            assert e.value.status_code == 409
        # retired: out of every customer answer
        async with world.maker() as db:
            await reg.retire_video(db, world.redis, await reg.video_by_code(db, code), actor="Owner")
        c, link_txt, i = await paths_after_retire()
        assert not c.get("name") and link_txt == "" and i.get("known") != "record"

    async def paths_after_retire():
        comment = await runtime._recall_post_product(world.redis, "facebook", "300_400")
        link = ""
        try:
            link = await link_preview.shared_link_context(f"{url}", world.redis, owner=KE, channel="whatsapp")
        except AssertionError:          # nothing on record: the crawler would be asked
            link = ""
        inbound = await vn._known_file(sha) or {}
        return comment, link, inbound
    run(go())


def test_removing_private_media_clears_it_and_what_came_from_it(world, tmp_path):
    from app.models.conversation import Conversation  # noqa: F401
    from app.models.message import Message

    async def go():
        async with world.maker() as db:
            row = await lib.save(db, sha256=SHA1, read={"status": "done", "frames": 4, "seconds": 5.0,
                                                         "has_audio": True, "speech": "my private words",
                                                         "description": "a customer's living room",
                                                         "sheet_name": "video_stills_x.jpg"},
                                 sheet_jpeg=b"\xff\xd8x", fp="ab" * 8, channel="whatsapp")
            await db.commit()
            code = row.code
            m = Message(wa_id="254700000001", direction="inbound", sender="user", media_type="video",
                        text="", raw_meta={"video": {"status": "done", "code": code, "speech": "my private words",
                                                     "description": "a customer's living room"}})
            db.add(m)
            await db.commit()
        (tmp_path / "video_stills_x.jpg").write_bytes(b"x")
        async with world.maker() as db:
            out = await reg.remove_media(db, world.redis, await reg.video_by_code(db, code), actor="Owner",
                                         media_dir=str(tmp_path))
            assert out["messages_scrubbed"] == 1 and out["files_removed"] == 1
        async with world.maker() as db:
            v = (await db.execute(select(VideoRecord).where(VideoRecord.code == code))).scalar_one()
            assert v.status == "removed" and v.speech is None and v.description is None and v.sheet_jpeg is None
            m = (await db.execute(select(Message))).scalars().one()
            assert "speech" not in m.raw_meta["video"] and m.raw_meta["video"]["removed"] is True
        assert await vn._known_file(SHA1) is None
        assert not (tmp_path / "video_stills_x.jpg").exists()
    run(go())


# ── the staff API, end to end ────────────────────────────────────────────────

def test_the_staff_api_registers_links_approves_publishes_and_looks_up(world):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.routers import product_records as router
    from app.routers.admin import get_current_agent

    app = FastAPI()
    app.state.redis = world.redis
    app.include_router(router.router, prefix="/api/admin")

    async def db_dep():
        async with world.maker() as s:
            yield s
    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[get_current_agent] = lambda: types.SimpleNamespace(
        id="a1", name="Ann", email="ann@x", is_superuser=True, role="admin")
    c = TestClient(app)
    r = c.post("/api/admin/records/videos", data={"sha256": SHA1, "title": "Silver tray reel"})
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    assert c.get("/api/admin/records/variants", params={"q": "communion tray"}).json()["products"][0]["variants"]
    bad = c.put(f"/api/admin/records/videos/{code}/products", json={"products": [{"product": "Communion Tray"}]})
    assert bad.status_code == 409 and bad.json()["detail"]["variants"]
    assert c.post(f"/api/admin/records/videos/{code}/approve", json={"description": "x" * 20}).status_code == 409
    assert c.put(f"/api/admin/records/videos/{code}/products", json={"products": [SILVER]}).status_code == 200
    ok = c.post(f"/api/admin/records/videos/{code}/approve", json={
        "description": "A silver tray on purple cloth",
        "evidence": [{"kind": "onscreen_text", "t_start": 2, "text": "ADVENT OFFER"}]})
    assert ok.status_code == 200 and ok.json()["verified"] is True
    assert c.post(f"/api/admin/records/videos/{code}/publications", json={
        "platform": "facebook", "post_id": "1_2", "url": "https://www.facebook.com/reel/4455667788/"}).status_code == 200
    look = c.get("/api/admin/records/lookup", params={"url": "https://facebook.com/reel/4455667788"}).json()
    assert look["record"]["code"] == code and "Silver / Large" in look["note"]
    assert c.get("/api/admin/posts/1_2/record").json()["record"]["code"] == code
    camp = c.post("/api/admin/records/campaigns", json={
        "name": "Ten", "offer": {"percent": 10}, "scope": "variants", "variant_skus": ["TRAY-SILVER-L"],
        "starts_at": "2026-12-01", "ends_at": "2026-12-31", "timezone": "Africa/Nairobi"})
    assert camp.status_code == 200 and camp.json()["status"] == "draft"
    # a date-only end means its LAST moment, Nairobi time
    assert camp.json()["ends_at"].startswith("2026-12-31T23:59:59")
    assert c.post(f"/api/admin/records/campaigns/{camp.json()['id']}/approve").json()["status"] == "approved"
    assert c.get(f"/api/admin/records/campaigns/{camp.json()['id']}/history").json()["history"][-1]["action"] == "approved"
    assert c.post(f"/api/admin/records/videos/{code}/remove", json={"confirm": "nope"}).status_code == 422
    q = c.post("/api/admin/records/quotes", json={"owner": KE, "product": "Communion Tray", "sku": "TRAY-SILVER-L",
                                                   "amount": 10800, "currency": "KES"})
    assert q.status_code == 200 and q.json()["amount"] == "10800.00"
    assert c.get("/api/admin/records/quotes", params={"owner": KE}).json()["quotes"][0]["status"] == "confirmed"


def test_customer_facing_behaviour_is_off_until_switched_on(world, monkeypatch):
    from app.agent import runtime

    async def go():
        code = await _reel(world, SHA1, [SILVER])
        await _publish(world, code, platform="facebook", post_id="7_8")
        monkeypatch.setattr(settings, "product_records", False)
        assert await runtime._registered_post_identity(world.redis, "facebook", "7_8") is None
        assert await vn._verified(SHA1, world.redis) is None
        monkeypatch.setattr(settings, "product_records", True)
        assert (await runtime._registered_post_identity(world.redis, "facebook", "7_8"))["name"] == "Communion Tray"
    run(go())


def test_urls_reduce_to_what_identifies_the_post():
    assert pr.url_key("https://m.facebook.com/reel/987654321?mibextid=x") == "fb:video:987654321"
    assert pr.url_key("https://www.facebook.com/story.php?story_fbid=22&id=11") == "fb:post:11_22"
    assert pr.url_key("https://www.instagram.com/reel/AbC_1-2/?igsh=q") == "ig:AbC_1-2"
    assert pr.url_key("https://vm.tiktok.com/@bh/video/7300/") == "tt:7300"
    assert pr.url_key("https://bethanyhouse.co.ke/shop/trays/?utm=x") == "bethanyhouse.co.ke/shop/trays"
    assert pr.find_vid("is VID-hv75gw7syq still there?") == "VID-HV75GW7SYQ"
    assert json.dumps(pr.url_key(None)) == "null"
