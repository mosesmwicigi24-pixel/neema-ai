"""Owner, 2026-12-14: Neema answered every video with "I can't open videos
from my side". A video is now read as a few stills tiled into one picture
(it rides in the turn like a photo) plus the sound of its first minute through
the voice-note engine, with the cost held down: one picture per video, no paid
listen for a silent clip, nothing past a minute, a file seen before is free,
and a daily ceiling. No model is called here; clips are generated, not real.
"""
import asyncio
import os
import shutil
import subprocess
import types
import uuid

import pytest

import app.main  # noqa: F401
from app.core.config import settings
from app.services import transcribe, video_frames as vf, video_notes as vn


class _Redis:
    def __init__(self):
        self.d = {}

    async def get(self, k):
        return self.d.get(k)

    async def set(self, k, v, ex=None):
        self.d[k] = v

    async def incr(self, k):
        self.d[k] = int(self.d.get(k, 0)) + 1
        return self.d[k]

    async def expire(self, k, s):
        return True

    async def publish(self, *a):
        return 0


def _heard(text="", status="done"):
    return types.SimpleNamespace(ok=status == "done" and bool(text.strip()), text=text,
                                 lang="en", status=status)


@pytest.fixture
def media_dir(tmp_path, monkeypatch):
    import app.routers.media as media
    monkeypatch.setattr(media, "MEDIA_DIR", str(tmp_path))
    monkeypatch.setattr(settings, "media_public_url", "https://neema.example.test")
    monkeypatch.setattr(settings, "video_reading", True)
    monkeypatch.setattr(settings, "video_read_daily_cap", 150)
    return tmp_path


def _fake_cut(monkeypatch, *, has_audio=True, loud=True, said="We need forty of these trays"):
    """Stand-ins for ffmpeg and the transcriber; counts what each was asked."""
    calls = {"sheet": 0, "sound": 0, "listen": 0}

    def sheet(src, dst, *, max_seconds=60.0):
        calls["sheet"] += 1
        open(dst, "wb").write(b"\xff\xd8stills")
        return {"frames": 4, "seconds": 12.0, "has_audio": has_audio}

    def sound(src, dst, *, max_seconds=60.0):
        calls["sound"] += 1
        if loud:
            open(dst, "wb").write(b"aac")
        return loud

    async def listen(path, *, kind="voice_note", redis=None):
        calls["listen"] += 1
        return _heard(said)
    monkeypatch.setattr(vf, "contact_sheet", sheet)
    monkeypatch.setattr(vf, "speech_track", sound)
    monkeypatch.setattr(transcribe, "transcribe_file", listen)
    return calls


def _clip(tmp_path, body=b"video-bytes-1"):
    p = tmp_path / f"clip-{uuid.uuid4().hex}.mp4"
    p.write_bytes(body)
    return str(p)


# ── the read: one picture, sound only when there is some ─────────────────────

def test_a_video_becomes_one_picture_and_its_words(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    r = asyncio.run(vn.read_file(_clip(media_dir), _Redis()))
    assert r["status"] == "done" and r["frames"] == 4 and r["cached"] is False
    assert r["speech"] == "We need forty of these trays"
    assert r["sheet_url"].startswith("https://neema.example.test/api/admin/media/video_stills_")
    assert os.path.isfile(media_dir / os.path.basename(r["sheet_url"]))
    assert calls == {"sheet": 1, "sound": 1, "listen": 1}


def test_a_silent_or_soundless_video_is_never_listened_to(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch, has_audio=False)
    r = asyncio.run(vn.read_file(_clip(media_dir), _Redis()))
    assert r["status"] == "done" and r["speech"] == "" and r["has_audio"] is False
    assert calls == {"sheet": 1, "sound": 0, "listen": 0}
    calls = _fake_cut(monkeypatch, has_audio=True, loud=False)
    r = asyncio.run(vn.read_file(_clip(media_dir, b"other"), _Redis()))
    assert r["status"] == "done" and r["speech"] == ""
    assert calls == {"sheet": 1, "sound": 1, "listen": 0}      # measured, not paid for


def test_the_same_file_again_costs_nothing(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    redis = _Redis()
    first = asyncio.run(vn.read_file(_clip(media_dir, b"our own clip"), redis))
    again = asyncio.run(vn.read_file(_clip(media_dir, b"our own clip"), redis))
    assert calls == {"sheet": 1, "sound": 1, "listen": 1}
    assert again["cached"] is True and again["sheet_url"] == first["sheet_url"]
    assert again["speech"] == first["speech"]
    # and it does not count against the day
    assert redis.d[vn._day_key()] == 1


def test_the_daily_ceiling_stops_paid_reads_and_says_why(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    monkeypatch.setattr(settings, "video_read_daily_cap", 2)
    redis = _Redis()
    out = [asyncio.run(vn.read_file(_clip(media_dir, b"v%d" % i), redis))["status"] for i in range(4)]
    assert out == ["done", "done", "failed:budget", "failed:budget"]
    assert calls["sheet"] == 2 and calls["listen"] == 2
    assert "today's limit" in vn.turn_line({"status": "failed:budget"})


def test_switched_off_too_large_and_unreadable_files_fail_closed(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    monkeypatch.setattr(settings, "video_reading", False)
    assert asyncio.run(vn.read_file(_clip(media_dir), _Redis()))["status"] == "failed:off"
    monkeypatch.setattr(settings, "video_reading", True)
    monkeypatch.setattr(settings, "video_read_max_bytes", 3)
    assert asyncio.run(vn.read_file(_clip(media_dir), _Redis()))["status"] == "failed:too_large"
    monkeypatch.setattr(settings, "video_read_max_bytes", 64_000_000)
    assert asyncio.run(vn.read_file(str(media_dir / "missing.mp4"), _Redis()))["status"] == "failed:fetch"

    def broken(src, dst, *, max_seconds=60.0):
        raise vf.VideoError("not_a_video")
    monkeypatch.setattr(vf, "contact_sheet", broken)
    assert asyncio.run(vn.read_file(_clip(media_dir), _Redis()))["status"] == "failed:not_a_video"
    assert calls["listen"] == 0


def test_a_failed_listen_still_leaves_the_stills(media_dir, monkeypatch):
    _fake_cut(monkeypatch)

    async def down(path, *, kind="voice_note", redis=None):
        raise RuntimeError("provider down")
    monkeypatch.setattr(transcribe, "transcribe_file", down)
    r = asyncio.run(vn.read_file(_clip(media_dir), _Redis()))
    assert r["status"] == "done" and r["speech"] == "" and r["sheet_url"]


# ── what Neema is told ───────────────────────────────────────────────────────

def test_the_line_says_what_the_video_carries():
    done = {"status": "done", "frames": 4, "seconds": 12.0, "has_audio": True, "speech": "forty trays please"}
    line = vn.turn_line(done)
    assert line.startswith("🎬 (video, 12s long — 4 stills from it, in order from its start, are attached as one picture")
    assert 'transcribed: "forty trays please"' in line
    assert "no speech could be made out" in vn.turn_line({**done, "speech": ""})
    assert "it has no sound" in vn.turn_line({**done, "speech": "", "has_audio": False})
    assert "one still from it is attached" in vn.turn_line({**done, "frames": 1})
    assert "its stills are not shown in this message" in vn.turn_line(done, shown=False)
    for bad in ({"status": "failed:not_a_video"}, {"status": "failed:whatever"}, None, {}):
        assert vn.turn_line(bad).startswith("🎬 (video — it could not be opened: ")


def test_the_prompt_says_she_sees_videos_and_when_to_ask_for_a_photo():
    from app.agent.prompt import build_system_prompt
    p = build_system_prompt(country_iso="KE", currency="KES")
    assert "VIDEOS — you SEE them" in p
    assert "never say you cannot open or watch videos" in p
    assert "the hub gives the\n  price" in p
    assert 'ONLY when the line says the\n  video "could not be opened"' in p
    assert "AN ATTACHMENT YOU CANNOT OPEN" in p          # documents and stickers, as before


# ── the turn: the token becomes the line and the picture ─────────────────────

def _stored(redis, owner, read):
    mid = str(uuid.uuid4())
    asyncio.run(vn._put(redis, mid, {**read, "owner": owner}))
    return mid


DONE = {"status": "done", "sheet_url": "https://neema.example.test/api/admin/media/video_stills_x.jpg",
        "frames": 4, "seconds": 9.0, "has_audio": False, "speech": ""}


def test_a_video_turn_carries_the_stills_as_its_picture():
    redis = _Redis()
    mid = _stored(redis, "whatsapp:2348000000001", DONE)
    text, media = asyncio.run(vn.resolve(f"This kind of tray\n{vn.token(mid)}", None,
                                         channel="whatsapp", key="2348000000001", redis=redis))
    assert text.startswith("This kind of tray\n🎬 (video, 9s long — 4 stills")
    assert media == {"type": "image", "url": DONE["sheet_url"], "caption": "", "from_video": True}
    assert "⟦video:" not in text


def test_a_photo_in_the_same_burst_keeps_its_place():
    redis = _Redis()
    mid = _stored(redis, "messenger:psid-1", DONE)
    photo = {"type": "image", "url": "https://x/photo.jpg", "caption": ""}
    text, media = asyncio.run(vn.resolve(vn.token(mid), photo, channel="messenger", key="psid-1", redis=redis))
    assert media is photo
    assert "its stills are not shown in this message" in text


def test_two_videos_in_a_burst_are_both_described_and_the_first_is_shown():
    redis = _Redis()
    a = _stored(redis, "whatsapp:1", DONE)
    b = _stored(redis, "whatsapp:1", {**DONE, "sheet_url": "https://neema.example.test/api/admin/media/b.jpg"})
    text, media = asyncio.run(vn.resolve(f"{vn.token(a)}\n{vn.token(b)}", None, channel="whatsapp", key="1", redis=redis))
    assert media["url"] == DONE["sheet_url"]
    assert text.count("🎬 (video") == 2 and text.count("not shown in this message") == 1


def test_a_token_resolves_only_for_the_customer_who_sent_the_video():
    redis = _Redis()
    mid = _stored(redis, "whatsapp:2348000000001", {**DONE, "speech": "private words"})
    text, media = asyncio.run(vn.resolve(vn.token(mid), None, channel="whatsapp", key="254700000002", redis=redis))
    assert media is None and "private words" not in text
    assert "could not be opened" in text
    # and a customer cannot type one in
    assert vn.strip_tokens(f"hello {vn.token(mid)}") == "hello "


def test_a_video_still_being_read_is_waited_for_then_given_up_on():
    redis = _Redis()
    mid = str(uuid.uuid4())

    async def late():
        await vn._put(redis, mid, {"status": "queued", "owner": "whatsapp:1"})
        task = asyncio.create_task(vn.resolve(vn.token(mid), None, channel="whatsapp", key="1",
                                              redis=redis, wait_seconds=5))
        await asyncio.sleep(0.2)
        await vn._put(redis, mid, {**DONE, "owner": "whatsapp:1"})
        return await task
    text, media = asyncio.run(late())
    assert media and media["from_video"] and "4 stills" in text

    never = str(uuid.uuid4())
    text, media = asyncio.run(vn.resolve(vn.token(never), None, channel="whatsapp", key="1",
                                         redis=redis, wait_seconds=0.6))
    assert media is None and "took too long to read" in text


def test_text_without_a_video_is_untouched():
    photo = {"type": "image", "url": "u"}
    assert asyncio.run(vn.resolve("how much is the tray?", photo, channel="whatsapp", key="1")) == (
        "how much is the tray?", photo)


# ── Messenger / Instagram: the send path and the burst ───────────────────────

def test_a_messenger_video_becomes_its_line_and_picture(monkeypatch):
    from app.agent import runtime
    redis = _Redis()
    mid = _stored(redis, "messenger:psid-9", {**DONE, "has_audio": True, "speech": "do you have this in gold"})
    monkeypatch.setattr(vn, "_app_redis", lambda: redis)
    text, media = asyncio.run(runtime._see_video(
        "", {"type": "video", "url": "https://cdn/x.mp4", "message_id": mid},
        channel="messenger", external_id="psid-9"))
    assert media["type"] == "image" and media["url"] == DONE["sheet_url"]
    assert 'transcribed: "do you have this in gold"' in text
    # a turn with no video passes through
    assert asyncio.run(runtime._see_video("hello", None, channel="messenger", external_id="psid-9")) == ("hello", None)


def test_a_past_video_reads_as_what_was_said_in_it():
    row = types.SimpleNamespace(media_type="video", raw_meta={"video": {"status": "done", "speech": "forty trays"}})
    assert vn.history_text(row) == '[the customer sent a video; the sound in it, transcribed: "forty trays"]'
    assert vn.history_text(types.SimpleNamespace(media_type="video", raw_meta={"video": {"status": "done"}})) == "[the customer sent a video]"
    assert vn.history_text(types.SimpleNamespace(media_type="video", raw_meta=None)) is None
    assert vn.history_text(types.SimpleNamespace(media_type="image", raw_meta={})) is None


def test_the_outcome_is_kept_and_only_a_failed_read_reaches_the_team(media_dir, monkeypatch):
    _fake_cut(monkeypatch)
    recorded = []

    async def record(message_id, read, redis):
        recorded.append(read)
    monkeypatch.setattr(vn, "_record", record)
    redis = _Redis()
    ok = asyncio.run(vn.interpret(uuid.uuid4(), path=_clip(media_dir), owner="whatsapp:1", redis=redis))
    assert ok["status"] == "done" and ok["owner"] == "whatsapp:1"
    bad = asyncio.run(vn.interpret(uuid.uuid4(), path=str(media_dir / "gone.mp4"), owner="whatsapp:1", redis=redis))
    assert bad["status"] == "failed:fetch"
    assert [r["status"] for r in recorded] == ["done", "failed:fetch"]


# ── ffmpeg's part, without ffmpeg ────────────────────────────────────────────

def test_the_plan_is_four_stills_over_at_most_a_minute():
    assert vf.plan(12.0, 60) == (12.0, 4)
    assert vf.plan(500.0, 60) == (60.0, 4)          # nothing is read past the first minute
    assert vf.plan(1.2, 60) == (1.2, 1)             # too short to differ: one still
    assert vf.plan(0, 60) == (60.0, 4)              # an unknown length reads up to the limit
    args = vf.sheet_args("in.mp4", "out.jpg", 12.0, 4)
    assert args[:2] == ["ffmpeg", "-y"] and "-an" in args and args[-1] == "out.jpg"
    assert "fps=4/12.000,scale=512:-2,tile=2x2" in args
    assert args[args.index("-t") + 1] == "12.000" and args[args.index("-frames:v") + 1] == "1"
    assert "tile=1x1" in " ".join(vf.sheet_args("in.mp4", "out.jpg", 1.2, 1))


def test_the_probe_and_the_loudness_reading():
    out = '{"streams":[{"codec_type":"video","duration":"12.0"},{"codec_type":"audio"}],"format":{"duration":"12.04"}}'
    assert vf.parse_probe(out) == {"duration": 12.04, "has_video": True, "has_audio": True}
    assert vf.parse_probe('{"streams":[{"codec_type":"audio"}],"format":{}}')["has_video"] is False
    assert vf.parse_probe("not json") == {"duration": 0.0, "has_video": False, "has_audio": False}
    assert vf.parse_volume("[Parsed_volumedetect] mean_volume: -21.3 dB\n max_volume: -3.0 dB") == (-21.3, -3.0)
    assert vf.parse_volume("mean_volume: -inf dB") == (-120.0, -120.0)
    assert vf.is_silent(-91.0, -91.0) and vf.is_silent(-50.0, -20.0) and vf.is_silent(-30.0, -40.0)
    assert not vf.is_silent(-21.3, -3.0)
    a = vf.audio_args("in.mp4", "out.m4a", 60)
    assert "-vn" in a and a[a.index("-t") + 1] == "60.000" and a[-1] == "out.m4a"


# ── ffmpeg's part, for real, on generated clips ──────────────────────────────

ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                            reason="ffmpeg is not installed on this machine")


def _make(path, *, seconds=6, size="640x360", sound=None):
    args = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size={size}:rate=25"]
    if sound:
        args += ["-f", "lavfi", "-i", sound, "-shortest", "-c:a", "aac"]
    args += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, check=True, capture_output=True)
    return str(path)


def _dims(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
                         capture_output=True, check=True).stdout.decode().strip()
    return tuple(int(x) for x in out.split(","))


@ffmpeg
def test_real_clips_give_one_tiled_picture(tmp_path):
    wide = vf.contact_sheet(_make(tmp_path / "wide.mp4", seconds=6), str(tmp_path / "wide.jpg"))
    assert wide == {"frames": 4, "seconds": 6.0, "has_audio": False}
    assert _dims(tmp_path / "wide.jpg") == (1024, 576)             # 2 x 2 of 512-wide stills
    short = vf.contact_sheet(_make(tmp_path / "short.mp4", seconds=1, size="360x640"), str(tmp_path / "short.jpg"))
    assert short["frames"] == 1 and _dims(tmp_path / "short.jpg") == (512, 910)
    long = vf.contact_sheet(_make(tmp_path / "long.mp4", seconds=9), str(tmp_path / "long.jpg"), max_seconds=4)
    assert long["seconds"] == 4.0
    with pytest.raises(vf.VideoError):
        vf.contact_sheet(str(tmp_path / "missing.mp4"), str(tmp_path / "x.jpg"))
    (tmp_path / "notes.mp4").write_text("this is not a video")
    with pytest.raises(vf.VideoError):
        vf.contact_sheet(str(tmp_path / "notes.mp4"), str(tmp_path / "y.jpg"))


@ffmpeg
def test_real_sound_is_cut_only_when_it_can_be_heard(tmp_path):
    tone = _make(tmp_path / "tone.mp4", sound="sine=frequency=440:duration=6")
    assert vf.probe(tone)["has_audio"] is True
    assert vf.speech_track(tone, str(tmp_path / "tone.m4a")) is True
    assert os.path.getsize(tmp_path / "tone.m4a") > 0
    hush = _make(tmp_path / "hush.mp4", sound="anullsrc=r=44100:cl=mono")
    assert vf.speech_track(hush, str(tmp_path / "hush.m4a")) is False


@ffmpeg
def test_a_real_clip_end_to_end_with_the_listener_stubbed(media_dir, monkeypatch):
    listened = []

    async def listen(path, *, kind="voice_note", redis=None):
        listened.append(os.path.getsize(path))
        return _heard("this kind of tray")
    monkeypatch.setattr(transcribe, "transcribe_file", listen)
    redis = _Redis()
    clip = _make(media_dir / "customer.mp4", sound="sine=frequency=300:duration=6")
    mid = uuid.uuid4()

    async def record(message_id, read, r):
        return None
    monkeypatch.setattr(vn, "_record", record)
    read = asyncio.run(vn.interpret(mid, path=clip, owner="whatsapp:2348000000001", redis=redis))
    assert read["status"] == "done" and read["speech"] == "this kind of tray" and len(listened) == 1
    sheet = media_dir / os.path.basename(read["sheet_url"])
    assert _dims(sheet) == (1024, 576)
    text, media = asyncio.run(vn.resolve(f"This kind of trail\n{vn.token(mid)}", None,
                                         channel="whatsapp", key="2348000000001", redis=redis))
    assert media["url"] == read["sheet_url"] and 'transcribed: "this kind of tray"' in text
    # the picture is one the turn's loader accepts
    from app.agent.media import load_image_block
    import app.agent.media as agent_media
    monkeypatch.setattr(agent_media, "MEDIA_DIR", str(media_dir))
    block = load_image_block(media["url"])
    assert block and block["type"] == "image" and block["source"]["media_type"] == "image/jpeg"
