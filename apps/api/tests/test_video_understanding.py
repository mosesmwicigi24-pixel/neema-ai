"""Owner, 2026-12-14: Neema answered every video with "I can't open videos
from my side". A video is now read as a few stills tiled into one picture
(it rides in the turn like a photo) plus the sound of its first minute through
the voice-note engine, with the cost held down: one picture per video, no paid
listen for a silent clip, nothing past a minute, and a daily ceiling.

Same day: "every video … should be saved in a database … a unique ID … if the
video do not have a unique identifier saved, then we run the decoding, which
now we charge once." The library (services/video_library) is looked up before
anything is paid for; here it is an in-memory stand-in, and
tests/test_video_library_db.py runs the real table.

No model is called here; clips are generated, not real.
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
    monkeypatch.setattr(settings, "video_repeat_shows_stills", False)
    _library(monkeypatch)
    return tmp_path


def _library(monkeypatch, *, down=False):
    """An in-memory video library with the real one's three doors."""
    from app.services import video_library as lib
    rows, written = {}, []

    async def known_file(sha):
        if down or sha not in rows:
            return None
        own = rows[sha]
        row = rows[own.get("same_as") or sha]
        row["times_seen"] += 1
        # a copy keeps its OWN sound; the description is the record's
        return {"status": "done", "code": row["code"], "known": "file", "frames": row["frames"],
                "seconds": row["seconds"], "has_audio": own["has_audio"], "speech": own["speech"],
                "lang": own["lang"], "description": row["description"], "sheet_name": row["sheet_name"],
                "times_seen": row["times_seen"], "cached": True}

    async def known_look(sha, fp, fresh, channel):
        if down or not fp:
            return None
        for other, row in rows.items():
            if not row.get("same_as") and lib.same_look(fp, row["fp"]) and abs(row["seconds"] - fresh["seconds"]) <= 0.6:
                row["times_seen"] += 1
                return {"status": "done", "code": row["code"], "known": "look", "frames": row["frames"],
                        "seconds": row["seconds"], "has_audio": row["has_audio"], "speech": "",
                        "lang": None, "description": row["description"], "cached": True,
                        "candidate_of": other}
        return None

    async def keep(sha, read, jpeg, fp, channel, described_by):
        if down:
            return None
        rows[sha] = {**read, "code": lib.code_for(sha), "fp": fp, "times_seen": 1, "channel": channel}
        written.append(sha)
        return rows[sha]["code"]
    async def keep_(sha, read, jpeg, fp, channel, described_by, same_as=None):
        code = await keep(sha, read, jpeg, fp, channel, described_by)
        if code and same_as:
            rows[sha]["same_as"] = same_as
        return code

    # the paid-read ledger (services/paid_reads) in memory: a day's budget of
    # VIDEO_READ_DAILY_CAP reads, one job per file
    ledger = {"jobs": {}, "reads": 0, "steps": {}}

    async def claim(sha):
        if sha in rows:
            return "done"
        if ledger["reads"] >= int(settings.video_read_daily_cap or 0):
            return "defer"
        ledger["reads"] += 1
        ledger["jobs"][sha] = "running"
        return "go"

    async def job_steps(sha):
        return dict(ledger["steps"].get(sha) or {})

    async def step(sha, name, result=None):
        ledger["steps"].setdefault(sha, {})[name] = (
            {"state": "begun"} if result is None else {"state": "done", "result": result})

    async def settle(sha, *, ok, paid):
        ledger["jobs"][sha] = "done" if ok else "failed"

    async def look_candidate(fp, fresh):
        if not fp:
            return None
        for other, row in rows.items():
            if not row.get("same_as") and lib.same_look(fp, row.get("fp")) and \
                    abs(row["seconds"] - fresh["seconds"]) <= 0.6:
                return other
        return None

    async def file_candidate(sha, candidate_id, detail):
        ledger.setdefault("candidates", []).append((sha, candidate_id))

    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(vn, "_known_file", known_file)
    monkeypatch.setattr(vn, "_known_look", known_look)
    monkeypatch.setattr(vn, "_keep", keep_)
    monkeypatch.setattr(vn, "_claim", claim)
    monkeypatch.setattr(vn, "_job_steps", job_steps)
    monkeypatch.setattr(vn, "_step", step)
    monkeypatch.setattr(vn, "_settle", settle)
    monkeypatch.setattr(vn, "_look_candidate", look_candidate)
    monkeypatch.setattr(vn, "_file_candidate", file_candidate)
    monkeypatch.setattr(vn, "_verified", nothing)
    monkeypatch.setattr(vn, "_sighting", nothing)
    _LEDGERS[0] = ledger
    return rows, written


_LEDGERS: list = [None]


def _fake_cut(monkeypatch, *, has_audio=True, loud=True, said="We need forty of these trays"):
    """Stand-ins for ffmpeg and the transcriber; counts what each was asked."""
    calls = {"sheet": 0, "sound": 0, "listen": 0, "describe": 0}

    async def describe(sheet_path):
        calls["describe"] += 1
        return "two round communion trays, one silver and one gold, on a purple cloth", "light-model"
    monkeypatch.setattr(vn, "describe", describe)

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
    assert calls == {"sheet": 1, "sound": 1, "listen": 1, "describe": 1}
    assert r["description"].startswith("two round communion trays")
    assert r["code"].startswith("VID-") and len(r["code"]) == 14 and r["known"] is None


def test_a_silent_or_soundless_video_is_never_listened_to(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch, has_audio=False)
    r = asyncio.run(vn.read_file(_clip(media_dir), _Redis()))
    assert r["status"] == "done" and r["speech"] == "" and r["has_audio"] is False
    assert calls == {"sheet": 1, "sound": 0, "listen": 0, "describe": 1}
    calls = _fake_cut(monkeypatch, has_audio=True, loud=False)
    r = asyncio.run(vn.read_file(_clip(media_dir, b"other"), _Redis()))
    assert r["status"] == "done" and r["speech"] == ""
    assert calls == {"sheet": 1, "sound": 1, "listen": 0, "describe": 1}      # measured, not paid for


def test_the_same_file_again_is_answered_from_its_record(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    redis = _Redis()
    first = asyncio.run(vn.read_file(_clip(media_dir, b"our own clip"), redis, channel="whatsapp"))
    again = asyncio.run(vn.read_file(_clip(media_dir, b"our own clip"), redis, channel="messenger"))
    # nothing is cut, heard or described a second time
    assert calls == {"sheet": 1, "sound": 1, "listen": 1, "describe": 1}
    assert again["known"] == "file" and again["cached"] is True
    assert again["code"] == first["code"]
    assert again["speech"] == first["speech"] and again["description"] == first["description"]
    assert again["times_seen"] == 2
    # and it does not count against the day
    assert _LEDGERS[0]["reads"] == 1


def test_the_id_is_the_files_own_and_never_changes():
    from app.services import video_library as lib
    sha = "3d7fd35bf2c41e83814236dfa2b29454" + "0" * 32
    assert lib.code_for(sha) == lib.code_for(sha) == "VID-HV75GW7SYQ"
    assert lib.code_for("f" * 64) != lib.code_for(sha)


def test_a_library_that_cannot_be_reached_never_costs_the_reply(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    _library(monkeypatch, down=True)
    r = asyncio.run(vn.read_file(_clip(media_dir), _Redis()))
    assert r["status"] == "done" and r["code"] is None and r["sheet_url"]
    assert calls["sheet"] == 1 and calls["listen"] == 1


def test_a_video_that_cannot_be_described_still_reaches_the_turn_with_its_stills(media_dir, monkeypatch):
    _fake_cut(monkeypatch)

    async def nothing(sheet_path):
        return "", None
    monkeypatch.setattr(vn, "describe", nothing)
    redis = _Redis()
    clip = _clip(media_dir, b"dark clip")
    first = asyncio.run(vn.read_file(clip, redis))
    assert first["status"] == "done" and first["description"] == ""
    # on record but with no description: its stills are shown again
    again = asyncio.run(vn.read_file(clip, redis))
    mid = _stored(redis, "whatsapp:1", again)
    text, media = asyncio.run(vn.resolve(vn.token(mid), None, channel="whatsapp", key="1", redis=redis))
    assert media and media["from_video"] and "stills from it" in text


def test_the_daily_ceiling_stops_paid_reads_and_says_why(media_dir, monkeypatch):
    calls = _fake_cut(monkeypatch)
    monkeypatch.setattr(settings, "video_read_daily_cap", 2)
    redis = _Redis()
    out = [asyncio.run(vn.read_file(_clip(media_dir, b"v%d" % i), redis))["status"] for i in range(4)]
    assert out == ["done", "done", "failed:budget", "failed:budget"]
    assert calls["listen"] == 2 and calls["describe"] == 2      # nothing paid past the ceiling
    # a video already on record is still answered past the ceiling
    assert asyncio.run(vn.read_file(_clip(media_dir, b"v0"), redis))["known"] == "file"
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
    named = vn.turn_line({**done, "code": "VID-HV75GW7SYQ", "description": "two trays, silver and gold"})
    assert named.startswith("🎬 (video VID-HV75GW7SYQ, 12s long — 4 stills")
    assert 'what it shows: "two trays, silver and gold"' in named
    record = vn.turn_line({**done, "code": "VID-HV75GW7SYQ", "known": "file",
                           "description": "two trays, silver and gold"}, shown=False)
    assert "— a video we have on record; what it shows: \"two trays, silver and gold\"" in record
    assert "attached" not in record
    assert "its stills are not shown in this message" in vn.turn_line(done, shown=False)
    for bad in ({"status": "failed:not_a_video"}, {"status": "failed:whatever"}, None, {}):
        assert vn.turn_line(bad).startswith("🎬 (video — it could not be opened: ")


def test_the_prompt_says_she_sees_videos_and_when_to_ask_for_a_photo():
    from app.agent.prompt import build_system_prompt
    p = build_system_prompt(country_iso="KE", currency="KES")
    assert "VIDEOS — you SEE them" in p
    assert "never say you cannot open or watch videos" in p
    assert "the hub gives the\n  price" in p
    assert 'When the line says "a video\n  we have on record", no picture is attached' in p
    assert 'ONLY when the line says the\n  video "could not be opened"' in p
    assert "AN ATTACHMENT YOU CANNOT OPEN" in p          # documents and stickers, as before


def test_the_prompt_says_to_name_both_and_ask_when_the_stills_fit_two_products():
    # Model check 49297584155: the search returned "Golden Communion Tray" and
    # "Gold bread tray" for a lidded gold tray and she stated the bread tray as fact.
    from app.agent.prompt import build_system_prompt
    p = " ".join(build_system_prompt(country_iso="KE", currency="KES").split())
    assert "could be TWO OR MORE of our products" in p
    assert "never state one as fact" in p
    assert "name each one with its hub price" in p
    assert "ask which they mean" in p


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


def test_a_video_on_record_is_answered_from_the_record_with_no_picture(monkeypatch):
    redis = _Redis()
    known = {**DONE, "code": "VID-HV75GW7SYQ", "known": "file",
             "description": "two round communion trays, one silver and one gold"}
    mid = _stored(redis, "whatsapp:1", known)
    text, media = asyncio.run(vn.resolve(f"how much\n{vn.token(mid)}", None, channel="whatsapp", key="1", redis=redis))
    assert media is None                                  # no image is sent to the model again
    assert "video VID-HV75GW7SYQ" in text and "a video we have on record" in text
    assert "one silver and one gold" in text
    # the switch sends the stills each time
    monkeypatch.setattr(settings, "video_repeat_shows_stills", True)
    text, media = asyncio.run(vn.resolve(vn.token(mid), None, channel="whatsapp", key="1", redis=redis))
    assert media and media["url"] == DONE["sheet_url"] and "4 stills" in text
    # a re-encoded copy shows ITS OWN stills: it is recognised by sight, not proven by the file
    monkeypatch.setattr(settings, "video_repeat_shows_stills", False)
    alike = _stored(redis, "whatsapp:1", {**known, "known": "look"})
    text, media = asyncio.run(vn.resolve(vn.token(alike), None, channel="whatsapp", key="1", redis=redis))
    assert media and media["from_video"] and "one silver and one gold" in text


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
def test_a_re_encoded_copy_is_the_same_video_and_a_recoloured_one_is_not(media_dir, monkeypatch):
    """The clip saved from Facebook and sent on WhatsApp: another file, the same
    pictures. And the trap: the same scene in another colour (the gold tray
    filmed where the silver one was) must NOT be taken for it."""
    from app.services import video_library as lib
    heard = []

    async def listen(path, *, kind="voice_note", redis=None):
        heard.append(1)
        return _heard("this kind of tray")

    async def describe(sheet_path):
        heard.append("described")
        return "a colour test card with a moving bar", "light-model"
    monkeypatch.setattr(transcribe, "transcribe_file", listen)
    monkeypatch.setattr(vn, "describe", describe)
    rows, written = _library(monkeypatch)
    redis = _Redis()
    original = _make(media_dir / "original.mp4", seconds=6, sound="sine=frequency=300:duration=6")
    first = asyncio.run(vn.read_file(original, redis))
    assert first["known"] is None and heard == [1, "described"]

    copy = str(media_dir / "copy.mp4")          # smaller, harder compressed, other audio rate
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", original, "-vf", "scale=480:-2", "-c:v", "libx264",
                    "-crf", "34", "-c:a", "aac", "-b:a", "32k", copy], check=True, capture_output=True)
    assert transcribe.file_hash(copy) != transcribe.file_hash(original)
    # By default a look-alike is only a CANDIDATE for staff review: the copy
    # is read as the new file it is, and offered to staff as a possible copy.
    assert settings.video_lookalike_match is False
    alone = asyncio.run(vn.read_file(copy, redis))
    assert alone["known"] is None and alone["code"] != first["code"]
    assert heard == [1, "described", 1, "described"]
    assert _LEDGERS[0]["candidates"] == [(transcribe.file_hash(copy), transcribe.file_hash(original))]
    written.remove(transcribe.file_hash(copy))
    rows.pop(transcribe.file_hash(copy))
    _LEDGERS[0]["steps"].pop(transcribe.file_hash(copy), None)   # as if never read
    heard.clear()
    heard.extend([1, "described"])

    # Switched on, the copy borrows the record's DESCRIPTION — never its
    # soundtrack: its own sound is listened to (a dubbed copy says other words).
    monkeypatch.setattr(settings, "video_lookalike_match", True)
    second = asyncio.run(vn.read_file(copy, redis))
    assert second["known"] == "look" and second["code"] == first["code"]
    assert second["speech"] == "this kind of tray" and second["description"] == first["description"]
    assert heard == [1, "described", 1]          # its own sound, no second description
    assert second["sheet_url"] != first["sheet_url"]      # its own stills ride in the turn
    # the copy is now known by its own file too
    assert asyncio.run(vn.read_file(copy, redis))["known"] == "file"
    monkeypatch.setattr(settings, "video_lookalike_match", False)

    tinted = str(media_dir / "tinted.mp4")       # same shapes, other colours
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", original, "-vf", "hue=h=90", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "copy", tinted], check=True, capture_output=True)
    third = asyncio.run(vn.read_file(tinted, redis))
    assert third["known"] is None and third["code"] != first["code"]
    bars = str(media_dir / "bars.mp4")           # another video of the same length
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "smptebars=duration=6:size=640x360:rate=25",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", bars], check=True, capture_output=True)
    other = asyncio.run(vn.read_file(bars, redis))
    assert other["known"] is None and len(written) == 4
    # one object in another colour, the rest of the picture untouched: a
    # coloured box over a quarter of the frame (the gold tray for the silver)
    boxed = str(media_dir / "boxed.mp4")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", original, "-vf",
                    "drawbox=x=40:y=40:w=160:h=120:color=gold@0.6:t=fill", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "copy", boxed], check=True, capture_output=True)
    assert asyncio.run(vn.read_file(boxed, redis))["known"] is None
    # the fingerprint itself
    fp = lib.fingerprint((media_dir / os.path.basename(first["sheet_url"])).read_bytes(), 4)
    assert fp and len(fp.split(".")) == 4 and lib.same_look(fp, fp)
    assert not lib.same_look(fp, None) and not lib.same_look(fp, fp.split(".")[0])
    assert lib.fingerprint(b"not a picture", 4) is None


@ffmpeg
def test_a_real_clip_end_to_end_with_the_listener_stubbed(media_dir, monkeypatch):
    listened = []

    async def listen(path, *, kind="voice_note", redis=None):
        listened.append(os.path.getsize(path))
        return _heard("this kind of tray")

    async def describe(sheet_path):
        return "a colour test card", "light-model"
    monkeypatch.setattr(transcribe, "transcribe_file", listen)
    monkeypatch.setattr(vn, "describe", describe)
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


# ── the description step speaks the shop's words (model check, 2026-12-14) ───

CATALOGUE = [{"name": n} for n in (
    "Golden Communion Tray", "Silver Communion Tray", "Gold bread tray", "Communion Refiller Kettle (Silver)",
    "Communion Refiller Kettle (Gold)", "Small Wooden Communion Tray (50 cups)", "Refiller Bottle — 1000 ml",
    "Chalice Cup - Medium Sized Gold Coated Stainless Steel", "Cassock", "Cassock", "", "ab")]


def test_the_shop_words_are_our_product_names_without_sizes_or_repeats():
    words = vn.shop_words(CATALOGUE)
    names = words.split("; ")
    assert "Golden Communion Tray" in names and "Gold bread tray" in names
    assert "Communion Refiller Kettle" in names and names.count("Communion Refiller Kettle") == 1
    assert "Small Wooden Communion Tray" in names and "Refiller Bottle" in names      # sizes dropped
    assert names.count("Cassock") == 1 and "" not in names and "ab" not in names
    assert names[0] == "Cassock"                                                       # the general kinds first
    assert vn.shop_words(None) == "" and vn.shop_words([]) == ""
    long = vn.shop_words([{"name": f"Item number {i} of the long list"} for i in range(400)], limit=300)
    assert len(long) <= 300 and not long.endswith(";")


def test_the_description_is_asked_for_the_shops_word_and_for_what_tells_twins_apart():
    plain = vn.describe_ask("")
    assert "UNCLEAR" in plain and "shop" not in plain          # no catalogue: asked as before
    ask = vn.describe_ask(vn.shop_words(CATALOGUE))
    assert ask.startswith(plain)
    assert "Golden Communion Tray" in ask and "Communion Refiller Kettle" in ask
    assert "the shop's word for that KIND of thing" in ask
    # Model check 49320639011: the saved description said "these read as CIBORIA" and
    # a repeat, answered from it alone, stated that as fact. It lists candidates now.
    assert 'end with a line starting "Could be:"' in ask
    assert "lists EVERY one of the shop's items this shape fits" in ask
    assert "answered from later WITHOUT the stills" in ask
    assert "only when something visible rules the others out" in ask
    assert "Never name a\nproduct" not in ask and "Never name a product the stills do not support" in ask
    assert "never state a price" in ask
    # the two products the first check missed are not spelled out as worked examples
    assert "KETTLE, not" not in ask and "TRAY, not" not in ask


def test_the_describer_is_given_the_shop_words_and_survives_without_them(monkeypatch, tmp_path):
    from app.agent import runtime
    asked = []

    class _LLM:
        async def complete(self, *, system, messages, tools):
            asked.append(messages[0]["content"][1]["text"])
            return types.SimpleNamespace(text="A gold communion tray with its lid on; cup holes not visible.")
    monkeypatch.setattr(runtime, "build_llm", lambda **kw: _LLM())
    monkeypatch.setattr(settings, "video_describe", True)
    monkeypatch.setattr(settings, "tier2_vision", True)
    import app.agent.media as agent_media
    monkeypatch.setattr(agent_media, "load_image_block", lambda p: {"type": "image", "source": {}})

    async def words():
        return vn.shop_words(CATALOGUE)
    monkeypatch.setattr(vn, "_shop_words", words)
    text, model = asyncio.run(vn.describe(str(tmp_path / "sheet.jpg")))
    assert text.startswith("A gold communion tray") and model == settings.tier2_model_light
    assert "Golden Communion Tray" in asked[0]

    async def none():
        return ""
    monkeypatch.setattr(vn, "_shop_words", none)
    asyncio.run(vn.describe(str(tmp_path / "sheet.jpg")))
    assert asked[1] == vn.describe_ask("")


# ── the search knows the everyday words for the kettle ──────────────────────

def test_a_teapot_or_a_jug_is_searched_in_the_refiller_range(monkeypatch):
    from app.agent import tools as t
    from app.core import vernacular
    from app.services import promotions
    for said in ("teapot", "gooseneck teapot", "tea pot", "a metal jug", "pouring jug", "steel pitcher"):
        assert "refiller" in vernacular.to_hub(said), said
    assert vernacular.to_hub("kettle") == "kettle"                        # the catalogue's own word: untouched
    assert vernacular.to_hub("communion tray") == "communion tray"        # nothing else moves

    rows = [{"id": i + 1, "name": n, "slug": n.lower().replace(" ", "-"), "category": "Communion Items",
             "description": "", "price": 5500.0, "currency": "KES", "aliases": []}
            for i, n in enumerate(("Communion Refiller Kettle (Silver)", "Communion Refiller Kettle (Gold)",
                                   "Refiller Bottle 500ML", "Chalice Cup - Medium Sized Gold Coated Stainless Steel",
                                   "Golden Communion Tray"))]

    async def catalog(db, redis):
        return rows

    async def no_campaign(redis):
        return None
    monkeypatch.setattr(t.svc, "catalog_items", catalog)
    monkeypatch.setattr(promotions, "campaign_now", no_campaign)

    def found(query):
        ctx = t.ToolContext(db=None, redis=None, wa_id="15550009880", currency="KES", channel="whatsapp")
        return [r["name"] for r in asyncio.run(t._search_catalog({"query": query}, ctx))["results"]]
    kettles = {"Communion Refiller Kettle (Silver)", "Communion Refiller Kettle (Gold)"}
    for query in ("teapot", "gooseneck teapot", "jug", "pouring jug", "metal jug"):
        got = set(found(query))
        assert kettles <= got and got <= kettles | {"Refiller Bottle 500ML"}, (query, got)   # found nothing before
    assert set(found("kettle")) == kettles                                # as asked, as before
    assert "Communion Refiller Kettle (Silver)" in found("steel jug with long spout")
    assert found("golden communion tray") == ["Golden Communion Tray"]


def test_the_line_keeps_the_candidates_at_the_end_of_a_full_length_description():
    text = ("shape " * 135).strip() + " Could be: Golden Communion Tray or Golden bread tray; cup holes not visible."
    assert 800 < len(text) <= 900                      # as long as the describer may return
    line = vn.turn_line({"status": "done", "frames": 4, "description": text, "known": "file"}, shown=False)
    assert "Could be: Golden Communion Tray or Golden bread tray" in line
