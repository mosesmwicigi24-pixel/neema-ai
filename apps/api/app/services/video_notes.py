"""A customer's video, understood (owner, 2026-12-14).

"I can't open videos from my side" was Neema's answer to every video on every
channel, and a colleague was flagged each time. A video is now read as what
Neema already understands:

  · STILLS — a few frames, evenly spaced, tiled into one picture that rides in
    the turn exactly as a photo does (same vision, same photo check, same rule
    that a price comes from the hub and never from a guess at a picture);
  · SOUND  — the first minute's sound, when there is any, through the
    voice-note engine (services/transcribe): its cache, its daily ceiling.

The cost is held down on purpose: one picture however long the video; no paid
listen for a silent clip; nothing past the first minute; and a daily ceiling,
past which a video is treated as it always was.

EVERY VIDEO IS PAID FOR ONCE (owner, 2026-12-14). What a read learns is kept
for good in the video library (services/video_library, table video_library)
under an ID of its own: the stills, the words in it, and a description of what
it shows, written once. A video is looked up there BEFORE anything is paid for,
by the file itself and by what it looks like (a re-encoded copy of a clip is
the same clip). A video on record is answered from the record.

The flow mirrors voice notes. The row is saved at once; the read runs in the
background; the turn carries a TOKEN that is resolved after the debounce
window into one line the prompt knows (prompt.py, VIDEOS), and the stills
become the turn's picture. A token resolves only for the customer who sent
that video. When a video cannot be read, Neema says so and asks for a photo,
and the team is flagged, as before.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
import uuid

from app.core.config import settings

_log = logging.getLogger("neema.video")
_bg: set = set()

TOKEN_RE = re.compile(r"⟦video:([0-9a-fA-F-]{36})⟧")
WAIT_SECONDS = 45          # how long a turn waits for a video still being read
_READ_TTL = 7 * 86400      # a read is kept for the conversation's working life
_LOCAL: dict[str, dict] = {}        # the reads, when there is no redis (tests, a redis outage)

# Why a video could not be read, in words for the team and for Neema.
REASONS = {
    "off": "video reading is switched off",
    "budget": "today's limit for reading videos is used up",
    "busy": "the video is still being read",
    "too_large": "the video is too large to read",
    "fetch": "the video could not be downloaded",
    "not_a_video": "the file is not a video that can be opened",
    "no_stills": "no picture could be taken from the video",
    "timeout": "the video took too long to read",
    "no_ffmpeg": "the video tool is not installed",
    "not_yours": "the video belongs to another conversation",
    "error": "the video could not be read",
}


def token(message_id) -> str:
    return f"⟦video:{message_id}⟧"


def strip_tokens(text: str | None) -> str:
    """Remove anything token-shaped from text a CUSTOMER typed."""
    return TOKEN_RE.sub("", text or "")


def owner_of(channel: str, key: str) -> str:
    return f"{channel}:{key}"


# ── what the agent reads ─────────────────────────────────────────────────────

def turn_line(read: dict | None, *, shown: bool = True) -> str:
    """The agent's view of one video, by how its read ended. `shown` is False
    when no stills ride in this turn (a photo already does, or the video is
    answered from its record)."""
    r = read or {}
    status = str(r.get("status") or "")
    if status != "done":
        why = REASONS.get(status.partition(":")[2] or "error", REASONS["error"])
        return f"🎬 (video — it could not be opened: {why})"
    if r.get("known") == "record":
        return (f"🎬 (video {r.get('code') or ''} — one of OUR OWN reels, registered by our team; "
                "see OUR VERIFIED RECORD below)")
    n = int(r.get("frames") or 1)
    secs = r.get("seconds")
    name = f" {r['code']}" if r.get("code") else ""
    length = f", {secs:g}s long" if isinstance(secs, (int, float)) and secs else ""
    described = " ".join(str(r.get("description") or "").split())
    on_record = r.get("known") == "file" and bool(described)
    if shown:
        stills = ("one still from it is attached" if n == 1
                  else f"{n} stills from it, in order from its start, are attached as one picture")
    elif on_record:
        stills = "a video we have on record"
    else:
        stills = "its stills are not shown in this message"
    what = f'; what it shows: "{described[:900]}"' if described else ""
    speech = " ".join(str(r.get("speech") or "").split())
    if speech:
        sound = f'; the sound in it, transcribed: "{speech[:600]}"'
    elif r.get("has_audio"):
        sound = "; no speech could be made out in its sound"
    else:
        sound = "; it has no sound"
    return f"🎬 (video{name}{length} — {stills}{what}{sound})"


def history_text(m) -> str | None:
    """A past video in the agent's history: what was said in it, when known."""
    if (getattr(m, "media_type", None) or "") != "video":
        return None
    meta = getattr(m, "raw_meta", None)
    v = meta.get("video") if isinstance(meta, dict) else None
    if not isinstance(v, dict) or v.get("status") != "done":
        return None
    speech = " ".join(str(v.get("speech") or "").split())
    shows = " ".join(str(v.get("description") or "").split())
    return ("[the customer sent a video" + (f" {v['code']}" if v.get("code") else "")
            + (f'; what it shows: "{shows[:300]}"' if shows else "")
            + (f'; the sound in it, transcribed: "{speech[:300]}"' if speech else "")
            + "]")


# ── storage ──────────────────────────────────────────────────────────────────

def _app_redis():
    try:
        from app.services import ai_budget
        return ai_budget._sink
    except Exception:
        return None


def _key(message_id) -> str:
    return f"video:read:{message_id}"


async def _put(redis, message_id, read: dict) -> None:
    _LOCAL[str(message_id)] = read
    if len(_LOCAL) > 500:
        for k in list(_LOCAL)[:100]:
            _LOCAL.pop(k, None)
    if redis is not None:
        try:
            await redis.set(_key(message_id), json.dumps(read), ex=_READ_TTL)
        except Exception:
            pass


async def _get(redis, message_id) -> dict | None:
    if redis is not None:
        try:
            raw = await redis.get(_key(message_id))
            if raw:
                return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
        except Exception:
            pass
    return _LOCAL.get(str(message_id))


def _sheet_name(sha: str) -> str:
    return f"video_stills_{sha[:32]}.jpg"


def _public_url(name: str) -> str:
    public = (settings.media_public_url or "").rstrip("/")
    return f"{public}/api/admin/media/{name}" if public else name


async def _fetch(url: str) -> str:
    """A Messenger/Instagram video to a temp file (the caller removes it)."""
    import httpx
    from app.services.video_frames import VideoError
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            resp = await client.get(url)
    except Exception as exc:
        raise VideoError("fetch") from exc
    if not resp.is_success or not resp.content:
        raise VideoError("fetch")
    if len(resp.content) > int(settings.video_read_max_bytes):
        raise VideoError("too_large")
    fd, path = tempfile.mkstemp(prefix="neema-video-", suffix=".video")
    with os.fdopen(fd, "wb") as f:
        f.write(resp.content)
    return path


# ── the library (each opens its own session; a library that cannot be
#    reached never costs the customer their reply) ─────────────────────────────

async def _known_file(sha: str) -> dict | None:
    """This exact file, from the library, or None."""
    try:
        from app.database import AsyncSessionLocal
        from app.routers.media import MEDIA_DIR
        from app.services import video_library as lib
        async with AsyncSessionLocal() as db:
            own, row = await lib.find_file_row(db, sha)
            if row is None:
                return None
            if row.status != "active":
                return None                     # retired or removed: never an answer
            read = lib.as_read(row, known="file", own=own)
            read["sheet_name"] = await asyncio.to_thread(lib.restore_sheet, own if own.sheet_jpeg else row,
                                                         MEDIA_DIR)
            read["times_seen"] = row.times_seen
            await db.commit()
            return read
    except Exception as exc:
        _log.info("video library not read: %s", exc)
        return None


async def _known_look(sha: str, fp: str | None, fresh: dict, channel: str | None) -> dict | None:
    """A re-encoded copy of a video on record (VIDEO_LOOKALIKE_MATCH only):
    the record's DESCRIPTION, never its soundtrack — a dubbed copy carries
    other words, so this file's own sound is read on its own. Remembered as a
    copy so its own hash finds it next time."""
    try:
        from app.database import AsyncSessionLocal
        from app.services import video_library as lib
        async with AsyncSessionLocal() as db:
            row = await lib.find_look(db, fp, int(fresh["frames"]), float(fresh["seconds"]))
            if row is None:
                return None
            read = lib.as_read(row, known="look")
            read["speech"], read["lang"] = "", None
            read["candidate_of"] = str(row.id)
            return read
    except Exception as exc:
        _log.info("video library not searched: %s", exc)
        return None


async def _look_candidate(fp: str | None, fresh: dict) -> str | None:
    """The record this clip LOOKS like, for staff review only (the id), or None."""
    try:
        from app.database import AsyncSessionLocal
        from app.services import video_library as lib
        async with AsyncSessionLocal() as db:
            row = await lib.find_look(db, fp, int(fresh["frames"]), float(fresh["seconds"]))
            return str(row.id) if row is not None else None
    except Exception as exc:
        _log.info("look-alike not searched: %s", exc)
        return None


async def _file_candidate(sha: str, candidate_id: str, detail: dict) -> None:
    """Offer this file to staff as a possible copy of a record."""
    try:
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert
        from datetime import datetime, timezone
        from app.database import AsyncSessionLocal
        from app.models.product_record import VideoMatchCandidate
        from app.models.video_record import VideoRecord
        async with AsyncSessionLocal() as db:
            row = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == sha))).scalar_one_or_none()
            if row is None or str(row.id) == candidate_id:
                return
            await db.execute(insert(VideoMatchCandidate).values(
                id=uuid.uuid4(), video_id=row.id, candidate_id=uuid.UUID(candidate_id), method="look",
                detail=detail, status="pending", created_at=datetime.now(timezone.utc))
                .on_conflict_do_nothing(constraint="uq_video_match_candidates"))
            await db.commit()
    except Exception as exc:
        _log.info("look-alike candidate not kept: %s", exc)


async def _verified(sha: str, redis) -> dict | None:
    """A reel staff registered and approved (PRODUCT_RECORDS): the answer."""
    from app.services import product_records as pr
    if not pr.enabled():
        return None
    return await pr.lookup(redis, sha256=sha)


async def _await_shared(sha: str, *, wait_seconds: float) -> dict | None:
    """Another caller is reading this very file: wait (bounded) for its
    record instead of paying for the same read twice."""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        known = await _known_file(sha)
        if known is not None or time.monotonic() >= deadline:
            return known
        await asyncio.sleep(1.0)


# ── the paid job (services/paid_reads), each in its own session ──────────────

async def _claim(sha: str) -> str:
    try:
        from app.database import AsyncSessionLocal
        from app.services import paid_reads
        async with AsyncSessionLocal() as db:
            return await paid_reads.claim(db, sha)
    except Exception as exc:
        _log.warning("paid read not reserved (deferred): %s", exc)
        return "defer"


async def _job_steps(sha: str) -> dict:
    try:
        from app.database import AsyncSessionLocal
        from app.services import paid_reads
        async with AsyncSessionLocal() as db:
            return await paid_reads.steps(db, sha)
    except Exception:
        return {}


async def _step(sha: str, name: str, result: dict | None = None) -> None:
    """Mark a paid step begun (result None) or done, on the job."""
    try:
        from app.database import AsyncSessionLocal
        from app.services import paid_reads
        async with AsyncSessionLocal() as db:
            if result is None:
                await paid_reads.begin(db, sha, name)
            else:
                await paid_reads.finish_step(db, sha, name, result)
    except Exception as exc:
        _log.info("paid step %s not recorded: %s", name, exc)


async def _settle(sha: str, *, ok: bool, paid: bool) -> None:
    try:
        from app.database import AsyncSessionLocal
        from app.services import paid_reads
        async with AsyncSessionLocal() as db:
            await paid_reads.settle(db, sha, ok=ok, paid=paid)
    except Exception as exc:
        _log.warning("paid read not settled: %s", exc)


async def _keep(sha: str, read: dict, sheet_jpeg: bytes | None, fp: str | None,
                channel: str | None, described_by: str | None, *,
                same_as: str | None = None) -> str | None:
    """Save a first read for good. Returns the record's ID. `same_as`: the
    record this file was matched to by its look (its own words are kept)."""
    try:
        from app.database import AsyncSessionLocal
        from app.models.video_record import VideoRecord
        from app.services import video_library as lib
        async with AsyncSessionLocal() as db:
            root = await db.get(VideoRecord, uuid.UUID(same_as)) if same_as else None
            row = await lib.save(db, sha256=sha, read=read, sheet_jpeg=sheet_jpeg, fp=fp,
                                 channel=channel, described_by=described_by, same_as=root)
            await db.commit()
            return row.code
    except Exception as exc:
        _log.warning("video not saved to the library: %s", exc)
        return None


_SHOP_WORDS: dict = {"at": 0.0, "text": ""}


def shop_words(catalog: list[dict] | None, *, limit: int = 2400) -> str:
    """Our own names for what we sell, for the description step: one line of
    product names, without sizes and codes, most general first. The first
    model check (2026-12-14) described the Golden Communion Tray as "a
    container with a domed lid" and the Refiller Kettle as "a gooseneck
    teapot": true, and useless to a catalogue search that knows them as a
    tray and a kettle."""
    seen, names = set(), []
    for p in catalog or []:
        name = str(p.get("name") or "")
        name = re.sub(r"\s*\([^)]*\)\s*$", "", name)                       # (Silver), (50 cups)
        name = re.sub(r"\s*[—–]\s*.*$", "", name)                           # — 1000 ml
        name = re.sub(r"\s+\d+\s*(?:ml|l|pcs|pieces|cups)\b.*$", "", name, flags=re.I)   # 500ML
        name = re.sub(r"\s+", " ", name).strip(" -")
        key = name.lower()
        if len(name) < 3 or key in seen:
            continue
        seen.add(key)
        names.append(name)
    out = "; ".join(sorted(names, key=lambda n: (len(n.split()), n.lower())))
    return out[:limit].rsplit(";", 1)[0] if len(out) > limit else out


async def _shop_words() -> str:
    """The catalogue's names, read at most every ten minutes. "" when the
    catalogue cannot be read: the description is then written without them."""
    now = time.monotonic()
    if _SHOP_WORDS["text"] and now - _SHOP_WORDS["at"] < 600:
        return _SHOP_WORDS["text"]
    try:
        from app.database import AsyncSessionLocal
        from app.services import messaging as svc
        async with AsyncSessionLocal() as db:
            text = shop_words(await svc.catalog_items(db, _app_redis()))
        if text:
            _SHOP_WORDS.update(at=now, text=text)
        return text
    except Exception as exc:
        _log.info("shop words not read for the video description: %s", exc)
        return ""


def describe_ask(words: str) -> str:
    """What the description step is asked, with our product names when known."""
    ask = (
        "These are stills from ONE video, in order from its start (left to right, "
        "top to bottom). In at most 90 words, say what it shows: each item (what "
        "it is, its colour or finish, how many, anything that tells one model "
        "from another such as the number of holes or tiers), any words or logo "
        "visible on screen, and the setting. If the stills are too dark or "
        "blurred to tell, reply with the single word UNCLEAR.")
    if words:
        ask += (
            "\n\nThis shop sells church goods. Its own names for them: " + words + ".\n"
            "Name each item with the shop's word for that KIND of thing where the stills "
            "support it (a long buttoned clerical robe is a CASSOCK, not a \"coat\"; the "
            "narrow band worn round the neck over it is a STOLE, not a \"scarf\"). A church "
            "shop's metalware is for the Lord's table: read its shape for what it is used "
            "for there before giving it a household name. This description is kept and "
            "answered from later WITHOUT the stills, so it must not settle what the stills "
            "leave open: describe the shape first, then end with a line starting \"Could be:\" "
            "that lists EVERY one of the shop's items this shape fits (up to four), and what "
            "would tell them apart and whether that is visible. A lid hides what is under it "
            "(cup holes, a bread plate, a bowl), and a single picture does not show size or "
            "how many tiers: in those cases there is more than one candidate. Write \"this "
            "is\" or \"reads as\" for one item only when something visible rules the others "
            "out. Never name a product the stills do not support, and never state a price.")
    return ask


async def describe(sheet_path: str) -> tuple[str, str | None]:
    """What the stills show, in plain words, written ONCE per video and kept
    in the library. ("", None) when it cannot be written: the stills still
    reach the turn."""
    if not (settings.video_describe and settings.tier2_vision):
        return "", None
    try:
        from app.agent.media import load_image_block
        from app.agent.runtime import build_llm
        block = await asyncio.to_thread(load_image_block, sheet_path)
        if not block:
            return "", None
        model = settings.tier2_model_light
        llm = build_llm(model=model, purpose="vision", cache=False)
        resp = await llm.complete(
            system=("You write a factual record of what a customer's video shows, for a "
                    "church-supplies shop's files. Only what can be SEEN. No price, no "
                    "praise, no guess at a brand or a product code."),
            messages=[{"role": "user", "content": [
                block,
                {"type": "text", "text": describe_ask(await _shop_words())},
            ]}],
            tools=[])
        text = " ".join((resp.text or "").split()).strip()
        if not text or text.upper().strip(".") == "UNCLEAR":
            return "", None
        return text[:900], model
    except Exception as exc:
        _log.info("video not described: %s", exc)
        return "", None


# ── the read ─────────────────────────────────────────────────────────────────

async def read_file(path: str, redis=None, *, channel: str | None = None) -> dict:
    """Stills, sound and a description from one local video file, or its
    record when it has been read before. Never raises. The result is
    {"status": "done", "code", "known", "sheet_url", "frames", "seconds",
    "has_audio", "speech", "lang", "description", "cached"} or
    {"status": "failed:<reason>"}. `known`: None (read now), "file" (this exact
    file is on record) or "look" (a re-encoded copy of a video on record)."""
    from app.services import transcribe, video_frames as vf, video_library as lib
    from app.routers.media import MEDIA_DIR
    if not settings.video_reading:
        return {"status": "failed:off"}
    try:
        if not path or not os.path.isfile(path):
            return {"status": "failed:fetch"}
        if os.path.getsize(path) > int(settings.video_read_max_bytes):
            return {"status": "failed:too_large"}
        sha = await asyncio.to_thread(transcribe.file_hash, path)
        # 0. One of our own reels, registered and approved by staff: the
        #    record is the answer. Nothing is cut, heard, described or priced
        #    from the video (PRODUCT_RECORDS).
        rec = await _verified(sha, redis)
        if rec is not None:
            return {"status": "done", "code": rec["code"], "known": "record", "record": rec,
                    "frames": 0, "seconds": None, "has_audio": False, "speech": "", "lang": None,
                    "description": rec.get("description") or "", "sheet_url": None, "cached": True}
        # 1. This file is on record: nothing is cut, heard or described again.
        known = await _known_file(sha)
        if known is not None:
            name = known.pop("sheet_name", None)
            return {**known, "sheet_url": _public_url(name) if name else None}
        # 2. Its stills (ffmpeg on our own machine: no charge), and what they
        #    look like, to recognise a re-encoded copy of a video on record.
        os.makedirs(MEDIA_DIR, exist_ok=True)
        name = _sheet_name(sha)
        sheet = os.path.join(MEDIA_DIR, name)
        max_s = float(settings.video_read_max_seconds)
        info = await asyncio.to_thread(vf.contact_sheet, path, sheet, max_seconds=max_s)
        with open(sheet, "rb") as f:
            jpeg = f.read()
        fp = await asyncio.to_thread(lib.fingerprint, jpeg, int(info["frames"]))
        read = {"status": "done", "code": None, "known": None, "sheet_name": name,
                "sheet_url": _public_url(name), "frames": info["frames"],
                "seconds": info["seconds"], "has_audio": bool(info["has_audio"]),
                "speech": "", "lang": None, "description": "", "cached": False}
        # A look-alike is a CANDIDATE for staff review; only with
        # VIDEO_LOOKALIKE_MATCH does it lend its description (never its
        # sound, never a product variant).
        alike, candidate = None, None
        if settings.video_lookalike_match:
            alike = await _known_look(sha, fp, read, channel)
            candidate = (alike or {}).get("candidate_of")
        else:
            candidate = await _look_candidate(fp, read)
        if alike is not None and not read["has_audio"]:
            # nothing to listen to and the look is on record: free
            out = {**alike, "sheet_url": read["sheet_url"], "frames": read["frames"],
                   "seconds": read["seconds"], "has_audio": False, "speech": ""}
            out.pop("sheet_name", None)
            out.pop("candidate_of", None)
            await _keep(sha, {**read, "description": ""}, None, fp, channel, None, same_as=candidate)
            return out
        # 3. Never seen: the one paid read — a job reserved BEFORE any
        #    provider is called. Concurrent forwards share it.
        decision = await _claim(sha)
        if decision in ("wait", "done"):
            shared = await _await_shared(sha, wait_seconds=WAIT_SECONDS if decision == "wait" else 0)
            if shared is not None:
                nm = shared.pop("sheet_name", None)
                return {**shared, "sheet_url": _public_url(nm) if nm else read["sheet_url"]}
            if decision == "wait":
                return {"status": "failed:busy"}
            decision = "defer"
        if decision != "go":
            return {"status": "failed:budget"}
        done_steps = await _job_steps(sha)
        paid = False
        try:
            if read["has_audio"]:
                prev = (done_steps.get("speech") or {})
                if prev.get("state") == "done":
                    read["speech"] = (prev.get("result") or {}).get("text") or ""
                    read["lang"] = (prev.get("result") or {}).get("lang")
                else:
                    fd, audio = tempfile.mkstemp(prefix="neema-video-", suffix=".m4a")
                    os.close(fd)
                    try:
                        if await asyncio.to_thread(vf.speech_track, path, audio, max_seconds=max_s):
                            await _step(sha, "speech")
                            paid = True
                            heard = await transcribe.transcribe_file(audio, kind="voice_note", redis=redis)
                            if heard.ok:
                                read["speech"], read["lang"] = heard.text.strip(), heard.lang
                            await _step(sha, "speech", {"text": read["speech"], "lang": read["lang"]})
                    except Exception as exc:        # the stills still stand without the sound
                        _log.info("video sound not read: %s", exc)
                    finally:
                        try:
                            os.remove(audio)
                        except OSError:
                            pass
            if alike is not None:
                read["description"], model = alike.get("description") or "", None
            else:
                prev = (done_steps.get("describe") or {})
                if prev.get("state") == "done":
                    read["description"] = (prev.get("result") or {}).get("text") or ""
                    model = (prev.get("result") or {}).get("model")
                elif settings.video_describe and settings.tier2_vision:
                    await _step(sha, "describe")
                    paid = True
                    read["description"], model = await describe(sheet)
                    await _step(sha, "describe", {"text": read["description"], "model": model})
                else:
                    model = None
            read["code"] = await _keep(sha, read, None if alike else jpeg, fp, channel, model,
                                       same_as=candidate if alike is not None else None)
        except BaseException:
            await _settle(sha, ok=False, paid=paid)
            raise
        await _settle(sha, ok=bool(read["code"]), paid=paid)
        if alike is not None:
            read["known"], read["code"] = "look", alike.get("code") or read["code"]
        elif candidate and read["code"]:
            await _file_candidate(sha, candidate, {"frames": read["frames"], "seconds": read["seconds"]})
        read.pop("sheet_name", None)
        return read
    except vf.VideoError as exc:
        return {"status": f"failed:{exc.reason}"}
    except Exception as exc:                 # noqa: BLE001 — a read never raises
        _log.exception("video read failed for %s: %s", path, exc)
        return {"status": "failed:error"}


async def interpret(message_id, *, path: str | None = None, url: str | None = None,
                    owner: str = "", redis=None) -> dict:
    """Read the video of one stored message and keep the outcome under its id."""
    redis = redis if redis is not None else _app_redis()
    await _put(redis, message_id, {"status": "queued", "owner": owner})
    from app.services.video_frames import VideoError
    fetched = None
    try:
        if not (path and os.path.isfile(path)) and url:
            from app.agent.media import _local_path
            local = _local_path(url)
            if local and os.path.isfile(local):
                path = local
            else:
                path = fetched = await _fetch(url)
        read = await read_file(path, redis, channel=owner.partition(":")[0] or None)
    except VideoError as exc:
        read = {"status": f"failed:{exc.reason}"}
    except Exception as exc:                 # noqa: BLE001
        _log.exception("video read failed for message %s: %s", message_id, exc)
        read = {"status": "failed:error"}
    finally:
        if fetched:
            try:
                os.remove(fetched)
            except OSError:
                pass
    read = {**read, "owner": owner}
    await _put(redis, message_id, read)
    await _record(message_id, read, redis)
    if read.get("code") and owner:
        await _sighting(read["code"], owner, message_id)
    return read


async def _sighting(code: str, owner: str, message_id) -> None:
    """This conversation has sent this video: its own footage stays scoped
    to it (services/product_records)."""
    try:
        from datetime import datetime, timezone
        from sqlalchemy import select
        from sqlalchemy.dialects.postgresql import insert
        from app.database import AsyncSessionLocal
        from app.models.product_record import VideoSighting
        from app.models.video_record import VideoRecord
        async with AsyncSessionLocal() as db:
            vid = (await db.execute(select(VideoRecord.id).where(VideoRecord.code == code))).scalar_one_or_none()
            if vid is None:
                return
            await db.execute(insert(VideoSighting).values(
                id=uuid.uuid4(), video_id=vid, owner=owner[:160], message_id=str(message_id)[:64],
                created_at=datetime.now(timezone.utc)).on_conflict_do_nothing(
                constraint="uq_video_sightings_owner"))
            await db.commit()
    except Exception as exc:
        _log.info("video sighting not kept: %s", exc)


async def _record(message_id, read: dict, redis) -> None:
    """Keep the outcome on the message (the history reads what was said in a
    past video), and flag the team when the video could not be read: then,
    and only then, a person has to look at it."""
    try:
        from sqlalchemy.orm.attributes import flag_modified
        from app.database import AsyncSessionLocal
        from app.models.message import Message
        async with AsyncSessionLocal() as db:
            row = await db.get(Message, uuid.UUID(str(message_id)))
            if row is None:
                return
            meta = dict(row.raw_meta) if isinstance(row.raw_meta, dict) else {}
            meta["video"] = {k: read.get(k) for k in ("status", "code", "known", "frames", "seconds",
                                                      "speech", "lang", "description", "sheet_url")
                             if read.get(k) not in (None, "")}
            row.raw_meta = meta
            flag_modified(row, "raw_meta")
            if read.get("status") != "done":
                await _flag(db, row, read, redis)
            await db.commit()
    except Exception as exc:
        _log.info("video outcome not recorded for %s: %s", message_id, exc)


async def _flag(db, row, read: dict, redis) -> None:
    from datetime import datetime, timezone
    from app.models.conversation import Conversation, InterceptMode
    from app.models.intercept import Intercept, InterceptAction
    conv = await db.get(Conversation, row.conversation_id)
    if conv is None or conv.intercept_mode == InterceptMode.human:
        return
    why = REASONS.get(str(read.get("status") or "").partition(":")[2] or "error", REASONS["error"])
    db.add(Intercept(conversation_id=conv.id, agent_id=None, action=InterceptAction.flag,
                     note=(f"Customer sent a video Neema could not read ({why}) — please review. "
                           "She is still answering in the thread and will ask them to "
                           "describe or photograph it."),
                     created_at=datetime.now(timezone.utc)))
    if redis is not None:
        try:
            await redis.publish(f"ws:channel:{conv.id}", json.dumps({
                "type": "intercept_changed", "conversationId": str(conv.id), "mode": "ai",
                "eventKind": "flag", "eventReason": "Customer sent a video — agent review required"}))
        except Exception:
            pass


def schedule(message_id, *, path: str | None = None, url: str | None = None,
             owner: str = "", redis=None) -> None:
    """Start the read in the background; the webhook never waits for it."""
    task = asyncio.create_task(interpret(message_id, path=path, url=url, owner=owner, redis=redis))
    _bg.add(task)
    task.add_done_callback(_bg.discard)


# ── the turn ─────────────────────────────────────────────────────────────────

async def resolve(text: str | None, media: dict | None, *, channel: str, key: str,
                  redis=None, wait_seconds: float = WAIT_SECONDS) -> tuple[str, dict | None]:
    """Turn every video token in `text` into its line, and make the first read
    video's stills the turn's picture when the turn carries no photo already.
    Waits, bounded, for a video still being read."""
    text = text or ""
    ids = list(dict.fromkeys(TOKEN_RE.findall(text)))
    if not ids:
        return text, media
    redis = redis if redis is not None else _app_redis()
    me = owner_of(channel, key)
    reads: dict[str, dict] = {}
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        for mid in ids:
            if mid in reads:
                continue
            r = await _get(redis, mid)
            if r and r.get("status") not in (None, "queued"):
                reads[mid] = r if r.get("owner") == me else {"status": "failed:not_yours"}
        if len(reads) == len(ids) or time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.5)
    has_photo = bool(media and media.get("type") == "image")
    shown = None
    question = " ".join(TOKEN_RE.sub(" ", text).split())
    notes: list[str] = []
    for mid in ids:
        r = reads.get(mid) or {"status": "failed:timeout"}
        show = False
        # A video on record with its description is answered from the record:
        # no picture is sent to the model again (VIDEO_REPEAT_SHOWS_STILLS
        # turns that back on).
        from_record = (r.get("known") == "file" and bool(r.get("description"))
                       and not settings.video_repeat_shows_stills)
        if (r.get("status") == "done" and r.get("sheet_url") and not has_photo
                and shown is None and not from_record):
            shown, show = mid, True
            media = {"type": "image", "url": r["sheet_url"], "caption": "", "from_video": True}
        text = text.replace(token(mid), turn_line(r, shown=show or r.get("status") != "done"))
        if r.get("known") == "record" and r.get("record"):
            try:
                from app.services import product_records as pr
                block = await pr.context(redis, r["record"], owner=me, channel=channel, question=question)
                if block and block not in notes:
                    notes.append(block)
            except Exception as exc:
                _log.info("record terms not added: %s", exc)
    return (text.strip() + "".join(notes)).strip(), media
