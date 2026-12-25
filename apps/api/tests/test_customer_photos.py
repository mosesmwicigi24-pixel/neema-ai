"""Synthetic provider and identity data only. No profile or model calls."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.config import settings
from app.routers import meta_webhook
from app.services import identity, meta_send
from app.services.customer_photos import conversation_photo, meta_photo

PIC = "https://platform-lookaside.fbsbx.com/mock/image?hash=test"
SECOND = "https://scontent.xx.fbcdn.net/another"


def handle(channel, photo=None, uid="123", person="one", page="9", confidence="deterministic"):
    raw = {"page_id": page}
    if photo:
        raw["profile_pic"] = photo
    return SimpleNamespace(channel=channel, person_id=person, external_id=uid,
                           raw_profile=raw, confidence=confidence)


def test_prefer_exact_handle_regardless_of_query_order():
    fb = handle("facebook", SECOND)
    dm = handle("messenger", PIC)
    for rows in ([fb, dm], [dm, fb]):
        assert conversation_photo(dm, rows) == PIC
        assert conversation_photo(fb, rows) == SECOND


def test_same_page_same_person_dm_or_no_photo():
    fb = handle("facebook")
    assert conversation_photo(fb, [fb, handle("messenger", PIC)]) == PIC
    for wrong in [handle("messenger", PIC, uid="456"), handle("messenger", PIC, page="8"),
                  handle("instagram", PIC), handle("messenger", PIC, person="two"),
                  handle("messenger", PIC, confidence="weak")]:
        assert conversation_photo(fb, [fb, wrong]) is None
    assert conversation_photo(fb, [handle("messenger", PIC)]) is None


def test_whatsapp_requires_a_single_unambiguous_verified_link():
    wa = handle("whatsapp", uid="wa")
    dm = handle("messenger", PIC)
    assert conversation_photo(wa, [wa, dm]) == PIC
    assert conversation_photo(wa, [wa, dm, handle("instagram", SECOND)]) is None
    assert conversation_photo(wa, [wa, handle("messenger", PIC, person="other")]) is None
    wa.confidence = "weak"
    assert conversation_photo(wa, [wa, dm]) is None


@pytest.mark.parametrize("value", [None, {}, "https://localhost/foo", "https://a.fbcdn.net.evil.test/a",
    "https://evil.test@a.fbcdn.net/a", "https://a.fbcdn.net:80/a", "https://a.fbcdn.net/a?access%5Ftoken=test",
    "http://a.fbcdn.net/a", "https://[oops/a", "data:image/png,test", "https://evil.test\\@a.fbcdn.net/pic"])
def test_reject_bad_or_credential_bearing_urls(value):
    assert meta_photo(value) is None


def test_comment_uses_only_author_picture():
    post = {"field": "feed", "value": {"item": "comment", "verb": "add", "from": {"id": "123"},
                                       "photo": SECOND, "message": PIC}}
    assert meta_webhook._parse_comment(post)["profile_pic"] is None
    data = {"url": PIC, "is_silhouette": True}
    post["value"]["from"]["picture"] = {"data": data}
    assert meta_webhook._parse_comment(post)["profile_pic"] is None
    data["is_silhouette"] = False
    assert meta_webhook._parse_comment(post)["profile_pic"] == PIC


def test_fetch_uses_correct_page_and_checks_response_identity(monkeypatch):
    monkeypatch.setattr(settings, "meta_page_token", "")
    monkeypatch.setattr(settings, "meta_page_tokens", "9:example")
    response = {"id": "123", "profile_pic": PIC}
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.get.return_value = SimpleNamespace(is_success=True, json=lambda:response)
    monkeypatch.setattr(meta_send.httpx, "AsyncClient", lambda:client)
    def read():
        return asyncio.run(meta_send.fetch_profile("123", page_id="9"))
    assert read()["profile_pic"] == PIC
    assert all(c.kwargs["headers"]["Authorization"] == "Bearer example" for c in client.get.await_args_list)
    response["id"] = "456"
    assert read() == {}
    response["id"] = "123"
    response["profile_pic"] = None
    assert read()["profile_pic"] is None
    del response["profile_pic"]
    assert "profile_pic" not in read()


def test_profile_gate_is_short_on_denial_and_separate_by_page(monkeypatch):
    cache = AsyncMock()
    cache.set.side_effect = [True, False, True]
    fetch = AsyncMock(side_effect=[{}, {"profile_pic": PIC}])
    monkeypatch.setattr(meta_send, "fetch_profile", fetch)
    def read(page):
        return asyncio.run(meta_webhook._dm_profile(cache, "messenger", "123", page))
    assert read("9") == {}
    assert read("9") == {}
    assert not cache.expire.called
    assert read("8") == {"profile_pic": PIC}
    assert cache.set.await_args_list[0].kwargs == {"nx": True, "ex": 900}
    assert cache.set.await_args_list[0].args[0] != cache.set.await_args_list[-1].args[0]
    assert cache.expire.await_args.args[-1] == 86400
    assert fetch.await_count == 2


def test_explicit_removal_but_not_a_failed_read_clears_old_picture(monkeypatch):
    ident = handle("messenger", PIC)
    monkeypatch.setattr(identity, "_select_identity", AsyncMock(return_value=ident))
    for profile, expected in [({}, PIC), ({"profile_pic": SECOND}, SECOND), ({"profile_pic": None}, None)]:
        asyncio.run(identity._resolve_or_create_person(AsyncMock(), "messenger", "123", raw_profile=profile))
        assert ident.raw_profile["profile_pic"] == expected


def test_change_of_owning_page_does_not_keep_an_old_portrait(monkeypatch):
    ident = handle("messenger", PIC)
    ident.raw_profile["other_field"] = "retained"
    monkeypatch.setattr(identity, "_select_identity", AsyncMock(return_value=ident))
    asyncio.run(identity._resolve_or_create_person(AsyncMock(), "messenger", "123",
                                                  raw_profile={"page_id": "8"}))
    assert ident.raw_profile == {"other_field": "retained", "page_id": "8", "page_conflict": True}


def test_same_display_name_is_never_photo_evidence():
    one = handle("whatsapp", uid="wa")
    two = handle("messenger", PIC, person="two")
    one.display_name = two.display_name = "Sample Customer"
    assert conversation_photo(one, [one, two]) is None
