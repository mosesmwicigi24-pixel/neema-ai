"""A colleague's PHOTO in a comment thread (owner, 2026-12-07: "Bishop Bell
1.jpeg: upload-media → 500: Internal Server Error" in two Facebook comment
threads). Text replies there go under the comment since the original comment
500; photos still went to the Send API as a DM, which Meta refuses for a
commenter with no DM open, and the refusal escaped as a bare 500. Now a photo
follows the same rule as text, and any refused send is a readable 502."""
import asyncio
import types

import pytest
from fastapi import HTTPException

import app.main  # noqa: F401
import app.services.conversation as convsvc
import app.services.meta_send as meta_send


class _DB:
    def __init__(self, conv):
        self.conv, self.added = conv, []

    async def execute(self, *_a, **_k):
        return types.SimpleNamespace(scalar_one_or_none=lambda: self.conv)

    def add(self, row):
        self.added.append(row)

    async def commit(self):
        pass

    async def refresh(self, row):
        row.id = "m1"
        row.created_at = None


def _conv(channel):
    return types.SimpleNamespace(id="c1", channel=channel, wa_id=None, external_id="psid1",
                                 person_id=None, last_message_at=None, last_message_preview=None)


def _wire(monkeypatch, *, ctx=None, window_mode="closed", fail=None):
    calls = {"photo": [], "dm": []}

    async def _noop(*a, **k):
        return None
    monkeypatch.setattr(convsvc, "_refuse_if_held_by_other", _noop)
    monkeypatch.setattr(convsvc, "_takeover_if_needed", _noop)

    async def _latest(db, cid):
        return types.SimpleNamespace(comment_context=ctx or {"page_id": "pg1"}, waba_msg_id="cmt_9")
    monkeypatch.setattr(convsvc, "_latest_inbound", _latest)

    async def _win(db, conv):
        return {"mode": window_mode}
    monkeypatch.setattr(convsvc, "messaging_window", _win)

    async def _photo(comment_id, url, caption=None, page_id=None, channel="facebook"):
        if fail:
            raise fail
        calls["photo"].append((comment_id, url, caption, page_id, channel))
        return "reply_1"
    monkeypatch.setattr(meta_send, "reply_to_comment_with_photo", _photo)

    async def _dm(recipient, media_type, url, caption, page_id=None, human_agent=False):
        if fail:
            raise fail
        calls["dm"].append((recipient, media_type, url, caption, human_agent))
    monkeypatch.setattr(meta_send, "send_meta_media", _dm)

    async def _page(channel, recipient):
        return "pg1"
    monkeypatch.setattr(meta_send, "page_of_contact", _page)
    return calls


def _send(conv, media_type="image", caption="Complete Cope Set"):
    db = _DB(conv)
    out = asyncio.run(convsvc.send_agent_media(db, "c1", types.SimpleNamespace(id="a1"),
                                               "https://neema.example/api/admin/media/x.jpg",
                                               media_type, caption, "Bishop Bell 1.jpeg"))
    return out, db


def test_a_photo_in_a_facebook_comment_thread_goes_under_the_comment(monkeypatch):
    calls = _wire(monkeypatch)
    out, db = _send(_conv("facebook"))
    assert calls["dm"] == []
    (comment_id, url, caption, page_id, channel), = calls["photo"]
    assert (comment_id, caption, page_id, channel) == ("cmt_9", "Complete Cope Set", "pg1", "facebook")
    assert url.endswith("/x.jpg")
    assert db.added[0].comment_context == {"reply_to": "cmt_9", "page_id": "pg1"}
    assert out["media_type"] == "image"


def test_a_commenter_with_no_dm_open_gets_the_photo_under_the_comment(monkeypatch):
    calls = _wire(monkeypatch, ctx={"post_id": "p1", "page_id": "pg1"}, window_mode="closed")
    _send(_conv("instagram"))
    assert calls["photo"] and not calls["dm"]


def test_a_closed_private_messenger_window_does_not_publish_a_photo(monkeypatch):
    calls = _wire(monkeypatch, ctx={"post_id": "p1", "page_id": "pg1"}, window_mode="closed")
    with pytest.raises(HTTPException, match="messaging window is closed"):
        _send(_conv("messenger"))
    assert not calls["photo"] and not calls["dm"]


def test_an_open_dm_thread_still_gets_the_photo_in_the_dm(monkeypatch):
    calls = _wire(monkeypatch, ctx={"post_id": "p1"}, window_mode="open")
    _send(_conv("messenger"))
    assert calls["dm"] and not calls["photo"]


def test_only_a_photo_can_go_under_a_comment(monkeypatch):
    _wire(monkeypatch)
    with pytest.raises(HTTPException) as e:
        _send(_conv("facebook"), media_type="document")
    assert e.value.status_code == 400 and "Only a photo" in e.value.detail


def test_a_refused_send_is_a_readable_502_not_a_bare_500(monkeypatch):
    _wire(monkeypatch, fail=RuntimeError("Meta photo reply to comment failed (400): no permission"))
    with pytest.raises(HTTPException) as e:
        _send(_conv("facebook"))
    assert e.value.status_code == 502
    assert "Couldn't send the image" in e.value.detail and "no permission" in e.value.detail


def test_the_photo_reply_body_and_instagram(monkeypatch):
    posted = []

    async def _post(path, body, what, page_id=None):
        posted.append((path, body, page_id))
        return {"id": "r1"}
    monkeypatch.setattr(meta_send, "_graph_post", _post)
    rid = asyncio.run(meta_send.reply_to_comment_with_photo(
        "cmt_9", "https://neema.example/api/admin/media/x.jpg", "See https://x.co here", page_id="pg1"))
    assert rid == "r1"
    path, body, page = posted[0]
    assert path == "cmt_9/comments" and page == "pg1"
    assert body["attachment_url"].startswith("https://neema.example/api/admin/media/x.jpg")
    assert "https://x.co" not in body.get("message", "")          # no links in public
    with pytest.raises(ValueError):
        asyncio.run(meta_send.reply_to_comment_with_photo("c", "https://u/x.jpg", channel="instagram"))
