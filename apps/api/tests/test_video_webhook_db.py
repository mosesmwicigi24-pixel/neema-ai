"""One video, from the WhatsApp webhook to Neema's turn, on real Postgres
(owner, 2026-12-14: "one real video development").

The video arrives as a webhook event; the real ingest saves it, the real
reader cuts and keeps it, and the real debounce step hands the turn to the
agent. What is replaced: Meta's media download (a generated file), ffmpeg's
cut (a generated stills sheet, so this runs where ffmpeg is not installed),
the description (a fixed sentence: no model is called) and the agent's run
itself, which records exactly what it was handed.
"""
import asyncio
import io
import os
import uuid

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.intercept import Intercept
from app.models.message import Message
from app.models.video_record import VideoRecord
from app.services import video_frames as vf, video_notes as vn, wa_native
from tests import test_calls_db as _calls, test_security_db as _security

pytestmark = _calls.pytestmark
fresh_db = _security.fresh_db
env = _calls.env

WA = "2348000000137"            # a made-up Nigerian number


def _sheet(seed: int) -> bytes:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (1024, 576), (90, 60, 140))
    d = ImageDraw.Draw(img)
    for i, (x, y) in enumerate(((0, 0), (512, 0), (0, 288), (512, 288))):
        d.ellipse([x + 60 + seed * 9, y + 40, x + 330 + i * 30, y + 240], fill=(210, 170 + seed * 7 % 60, 40 + i * 30))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=88)
    return out.getvalue()


@pytest.fixture
def wired(env, tmp_path, monkeypatch):
    """The WhatsApp path with its outside edges replaced; returns what the
    agent was handed and how often each paid step ran."""
    import app.routers.media as media
    from app.agent import runtime
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example.test")
    monkeypatch.setattr(settings, "video_reading", True)
    monkeypatch.setattr(settings, "waba_token", "synthetic")
    state = {"turns": [], "described": 0, "cut": 0, "files": {}, "broken": set(),
             "redis": _calls.FakeRedis()}

    async def download(media_id):
        path = tmp_path / f"wa_{media_id}.mp4"
        path.write_bytes(state["files"].get(media_id, b"video:" + media_id.encode()))
        return f"https://neema.example.test/api/admin/media/wa_{media_id}.mp4", str(path)

    def cut(src, dst, *, max_seconds=60.0):
        if os.path.basename(src) in state["broken"]:
            raise vf.VideoError("not_a_video")
        state["cut"] += 1
        with open(dst, "wb") as fh:
            fh.write(_sheet(len(open(src, "rb").read())))
        return {"frames": 4, "seconds": 9.0, "has_audio": False}

    async def describe(sheet_path):
        state["described"] += 1
        return "two round communion trays on a purple cloth, one silver and one gold", "light-model"

    async def schedule_reply(redis, wa_id, text, dedup, media=None, inbound_ids=None, **kw):
        state["turns"].append({"wa_id": wa_id, "text": text, "media": media, "ids": inbound_ids})

    async def no_presence(*a, **k):
        return None
    monkeypatch.setattr(wa_native, "download_media", download)
    monkeypatch.setattr(vf, "contact_sheet", cut)
    monkeypatch.setattr(vn, "describe", describe)
    monkeypatch.setattr(runtime, "schedule_reply", schedule_reply)
    monkeypatch.setattr(wa_native, "_mark_read_and_typing", no_presence)
    monkeypatch.setattr(wa_native, "reply_wait", lambda *a, **k: _zero())
    return state


async def _zero():
    return 0.0


def _payload(wamid: str, media_id: str, caption: str | None = None) -> dict:
    video = {"id": media_id, "mime_type": "video/mp4"}
    if caption:
        video["caption"] = caption
    return {"entry": [{"changes": [{"field": "messages", "value": {
        "contacts": [{"wa_id": WA, "profile": {"name": "Synthetic Customer"}}],
        "messages": [{"from": WA, "id": wamid, "timestamp": "1797240000", "type": "video", "video": video}],
    }}]}]}


async def _deliver(payload, redis):
    # A redis with no list commands: the debounce buffer is skipped and the
    # turn is handed over at once, as it is when redis is down.
    ok, failed = await wa_native.handle_webhook(payload, redis)
    for _ in range(40):                       # the read and the reply run in the background
        pending = [t for t in (*wa_native._bg_tasks, *vn._bg) if not t.done()]
        if not pending:
            break
        await asyncio.gather(*pending, return_exceptions=True)
    return ok, failed


def test_a_video_from_the_webhook_reaches_the_turn_as_stills_and_is_kept(env, wired):
    async def go():
        assert await _deliver(_payload("wamid.video.1", "9001", "This kind of tray"), wired["redis"]) == (1, 0)
        assert len(wired["turns"]) == 1
        turn = wired["turns"][0]
        assert turn["wa_id"] == WA
        # the caption, then the line that says what the video carries
        assert turn["text"].startswith("This kind of tray\n🎬 (video VID-")
        assert "4 stills from it, in order from its start, are attached as one picture" in turn["text"]
        assert "one silver and one gold" in turn["text"]
        assert "could not be opened" not in turn["text"] and "⟦video:" not in turn["text"]
        # the stills are the turn's picture, a file the turn's loader can read
        media = turn["media"]
        assert media and media["type"] == "image" and media["from_video"] is True
        assert os.path.basename(media["url"]).startswith("video_stills_")
        from app.agent.media import load_image_block
        import app.agent.media as agent_media
        import app.routers.media as media_router
        agent_media.MEDIA_DIR = media_router.MEDIA_DIR
        assert load_image_block(media["url"])["source"]["media_type"] == "image/jpeg"

        async with env.maker() as db:
            row = await db.get(Message, uuid.UUID(turn["ids"][0]))
            assert row.media_type == "video" and str(row.id) in (turn["ids"] or [])
            kept = row.raw_meta["video"]
            assert kept["status"] == "done" and kept["code"].startswith("VID-")
            # read, so no "cannot open" flag for the team
            flags = (await db.execute(select(Intercept).where(Intercept.conversation_id == row.conversation_id))).scalars().all()
            assert flags == []
            rec = (await db.execute(select(VideoRecord).where(VideoRecord.code == kept["code"]))).scalar_one()
            assert rec.description.startswith("two round communion trays") and rec.sheet_jpeg
            assert rec.first_channel == "whatsapp" and rec.times_seen == 1
        assert wired["cut"] == 1 and wired["described"] == 1
    asyncio.run(go())


def test_the_same_video_sent_again_is_answered_from_its_record(env, wired):
    async def go():
        wired["files"]["9002"] = b"video:9001"            # the same file under a new media id
        assert await _deliver(_payload("wamid.video.2", "9002"), wired["redis"]) == (1, 0)
        turn = wired["turns"][-1]
        assert "a video we have on record" in turn["text"] and "one silver and one gold" in turn["text"]
        assert turn["media"] is None                      # no picture goes to the model again
        assert wired["cut"] == 0 and wired["described"] == 0      # nothing cut or described again
        async with env.maker() as db:
            rec = (await db.execute(select(VideoRecord).where(VideoRecord.same_as.is_(None),
                                                              VideoRecord.first_channel == "whatsapp"))).scalars().all()
            assert len(rec) == 1 and rec[0].times_seen == 2
    asyncio.run(go())


def test_a_video_that_cannot_be_read_says_so_and_flags_the_team(env, wired):
    async def go():
        wired["broken"].add("wa_9003.mp4")
        assert await _deliver(_payload("wamid.video.3", "9003"), wired["redis"]) == (1, 0)
        turn = wired["turns"][-1]
        assert turn["text"] == "🎬 (video — it could not be opened: the file is not a video that can be opened)"
        assert turn["media"] is None
        async with env.maker() as db:
            row = await db.get(Message, uuid.UUID(turn["ids"][0]))
            assert row.raw_meta["video"]["status"] == "failed:not_a_video"
            flags = (await db.execute(select(Intercept).where(Intercept.conversation_id == row.conversation_id))).scalars().all()
            assert len(flags) == 1 and "could not read" in flags[0].note and "not a video" in flags[0].note
    asyncio.run(go())


def test_with_video_reading_off_the_old_behaviour_returns(env, wired, monkeypatch):
    monkeypatch.setattr(settings, "video_reading", False)

    async def go():
        assert await _deliver(_payload("wamid.video.4", "9004"), wired["redis"]) == (1, 0)
        turn = wired["turns"][-1]
        assert turn["text"] == "(the customer sent a video)" and turn["media"] is None
        async with env.maker() as db:
            row = await db.get(Message, uuid.UUID(turn["ids"][0]))
            flags = (await db.execute(select(Intercept).where(Intercept.conversation_id == row.conversation_id))).scalars().all()
            assert any("cannot open" in (f.note or "") for f in flags)
    asyncio.run(go())


def test_a_messenger_video_is_fetched_read_and_shown(env, wired, tmp_path, monkeypatch):
    from app.agent import runtime
    psid = "psid-synthetic-474"
    clip = tmp_path / "messenger.video"
    clip.write_bytes(b"messenger video bytes")

    async def fetch(url):
        copy = tmp_path / f"fetched-{uuid.uuid4().hex}.video"
        copy.write_bytes(clip.read_bytes())
        return str(copy)
    monkeypatch.setattr(vn, "_fetch", fetch)

    async def go():
        async with env.maker() as db:
            row = Message(channel="messenger", external_id=psid, direction="inbound", sender="user",
                          media_type="video", media_url="https://cdn.example.test/v.mp4")
            db.add(row)
            await db.commit()
            mid = str(row.id)
        read = await vn.interpret(uuid.UUID(mid), url="https://cdn.example.test/v.mp4",
                                  owner=vn.owner_of("messenger", psid), redis=None)
        assert read["status"] == "done" and read["code"].startswith("VID-")
        text, media = await runtime._see_video(
            "", {"type": "video", "url": "https://cdn.example.test/v.mp4", "message_id": mid},
            channel="messenger", external_id=psid)
        assert media and media["type"] == "image" and "4 stills" in text
        # another customer cannot resolve this video's token
        text, media = await runtime._see_video(
            "", {"type": "video", "url": "x", "message_id": mid}, channel="messenger", external_id="someone-else")
        assert media is None and "could not be opened" in text
    asyncio.run(go())
