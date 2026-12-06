"""The inbox's comment card shows the post's picture from a link that works NOW.

The picture stored with a comment is a signed Meta CDN link; it expires long
before the 14-day post-context record does, and an expired link is a broken
image — the card then showed words and no picture (owner, 2026-12-04).
GET /admin/post-media/{post_id} re-reads the post. No network, no database.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.routers import admin
from app.services import meta_send


class _Redis:
    def __init__(self, data=None):
        self.data = dict(data or {})
        self.ttls = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value, ex=None):
        self.data[key] = value
        self.ttls[key] = ex

    async def ttl(self, key):
        return 5000 if key in self.data else -2


def _request(redis):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(redis=redis)))


def _call(post_id, redis, channel="facebook"):
    return asyncio.run(admin.post_media(post_id, _request(redis), channel=channel, agent=None))


def _fresh(monkeypatch, ctx, seen=None):
    async def fake(post_id, channel="facebook"):
        if seen is not None:
            seen.append((post_id, channel))
        return dict(ctx)
    monkeypatch.setattr(meta_send, "fetch_post_context", fake)


def test_it_hands_back_a_fresh_picture_and_what_kind_of_post_it_is(monkeypatch):
    _fresh(monkeypatch, {"post_id": "P1", "title": "A cassock", "caption": "A cassock",
                         "permalink": "https://www.facebook.com/reel/1",
                         "thumb": "https://cdn.example/fresh.jpg",
                         "media_type": "video", "has_video": True})
    out = _call("P1", _Redis())
    assert out == {"thumb": "https://cdn.example/fresh.jpg", "media_type": "video",
                   "has_video": True, "permalink": "https://www.facebook.com/reel/1"}


def test_the_stored_context_gets_the_new_picture_and_keeps_everything_else(monkeypatch):
    stored = {"post_id": "P1", "title": "A cassock", "caption": "The whole caption",
              "permalink": "https://www.facebook.com/reel/1",
              "thumb": "https://cdn.example/expired.jpg", "media_type": "video", "has_video": True}
    redis = _Redis({"meta:postctx:v2:facebook:P1": json.dumps(stored)})
    _fresh(monkeypatch, {**stored, "thumb": "https://cdn.example/fresh.jpg", "caption": "Re-read"})

    _call("P1", redis)

    record = json.loads(redis.data["meta:postctx:v2:facebook:P1"])
    assert record == {**stored, "thumb": "https://cdn.example/fresh.jpg"}   # caption untouched
    assert redis.ttls["meta:postctx:v2:facebook:P1"] == 5000                # its own lifetime kept


def test_no_context_record_is_created_where_there_was_none(monkeypatch):
    redis = _Redis()
    _fresh(monkeypatch, {"thumb": "https://cdn.example/fresh.jpg"})
    _call("P1", redis)
    assert "meta:postctx:v2:facebook:P1" not in redis.data


def test_a_second_ask_within_the_half_hour_does_not_read_meta_again(monkeypatch):
    seen = []
    redis = _Redis()
    _fresh(monkeypatch, {"thumb": "https://cdn.example/fresh.jpg"}, seen)
    first = _call("P1", redis)
    second = _call("P1", redis)
    assert first == second and len(seen) == 1
    assert redis.ttls["meta:postmedia:facebook:P1"] == 1800


def test_instagram_is_read_as_instagram_and_anything_else_as_facebook(monkeypatch):
    seen = []
    _fresh(monkeypatch, {"thumb": "https://cdn.example/x.jpg"}, seen)
    _call("M1", _Redis(), channel="instagram")
    _call("P2", _Redis(), channel="tiktok")
    assert seen == [("M1", "instagram"), ("P2", "facebook")]


@pytest.mark.parametrize("ctx", [{}, {"thumb": ""}, {"title": "words only"}])
def test_a_post_with_no_picture_is_a_404_and_nothing_is_remembered(monkeypatch, ctx):
    redis = _Redis()
    _fresh(monkeypatch, ctx)
    with pytest.raises(HTTPException) as err:
        _call("P1", redis)
    assert err.value.status_code == 404
    assert redis.data == {}


def test_it_works_without_redis(monkeypatch):
    _fresh(monkeypatch, {"thumb": "https://cdn.example/fresh.jpg"})
    assert _call("P1", None)["thumb"] == "https://cdn.example/fresh.jpg"
