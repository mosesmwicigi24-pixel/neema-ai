"""The video library: recognise a video Neema has read before (owner, 2026-12-14).

"On social media you may find that content being visible for many years …
if the video do not have a unique identifier saved, then we run the decoding,
which now we charge once."

A video is recognised in two ways, both free:

  · the FILE itself, by its SHA-256. A WhatsApp forward keeps the file as it
    is, so the same clip forwarded by a hundred customers is one record;
  · what it LOOKS like. A clip saved from Facebook and sent on WhatsApp has
    been re-encoded: another file, the same pictures. Its stills are reduced
    to a fingerprint (shape AND colour, so a gold tray is not taken for the
    silver one filmed on the same table) and compared with the records of the
    same length.

Everything about a record lives in the database, the stills included, under a
short ID ("VID-7K2M9QXA4T") that never changes.
"""
from __future__ import annotations

import base64
import io
import os
from datetime import datetime, timezone

from sqlalchemy import select

from app.models.video_record import VideoRecord
from app.models import product_record as _product_record  # noqa: F401 — registers the record tables

GRID = 8                       # each still: 8 x 8 brightness steps …
COLOURS = 6                    # … and a 6 x 6 grid of colour
SHAPE_BITS_APART = 6           # per still, of 64: how far two encodings of one frame drift
# Colour, per still, on a 0-255 scale. Measured on generated clips (2026-12-14):
# a harder, smaller, brightened re-encode drifts 4 on average and 10 at worst;
# a 25-degree hue turn already drifts 13-17 and 36-45. The same scene with one
# object in another colour moves a few cells a lot: the worst cell decides.
COLOUR_MEAN_APART = 8
COLOUR_CELL_APART = 28
SECONDS_APART = 0.6


def code_for(sha256: str) -> str:
    """The record's ID: stable for a file, short enough to say aloud."""
    raw = base64.b32encode(bytes.fromhex(sha256[:16])).decode("ascii").rstrip("=")
    return "VID-" + raw[:10]


def _cells(sheet_jpeg: bytes, frames: int):
    from PIL import Image
    img = Image.open(io.BytesIO(sheet_jpeg)).convert("RGB")
    if frames <= 1:
        return [img]
    w, h = img.size
    return [img.crop((x * w // 2, y * h // 2, (x + 1) * w // 2, (y + 1) * h // 2))
            for y in (0, 1) for x in (0, 1)]


def fingerprint(sheet_jpeg: bytes, frames: int) -> str | None:
    """What the stills look like, as text: per still, 64 bits of shape (is each
    spot brighter than its neighbour) and a 6 x 6 grid of colour. None when
    the picture cannot be read."""
    try:
        from PIL import Image
        parts = []
        for cell in _cells(sheet_jpeg, frames):
            g = cell.convert("L").resize((GRID + 1, GRID), Image.BILINEAR)
            px = list(g.getdata())
            bits = 0
            for y in range(GRID):
                for x in range(GRID):
                    bits = (bits << 1) | (1 if px[y * (GRID + 1) + x] > px[y * (GRID + 1) + x + 1] else 0)
            colour = cell.resize((COLOURS, COLOURS), Image.BOX).tobytes()
            parts.append(f"{bits:016x}{colour.hex()}")
        return ".".join(parts)
    except Exception:
        return None


def same_look(a: str | None, b: str | None) -> bool:
    """Are two fingerprints the same clip? EVERY still must agree in shape and
    in colour: one differing still is a different video."""
    if not a or not b:
        return False
    pa, pb = a.split("."), b.split(".")
    if len(pa) != len(pb):
        return False
    for x, y in zip(pa, pb):
        if len(x) != len(y) or len(x) < 16:
            return False
        if bin(int(x[:16], 16) ^ int(y[:16], 16)).count("1") > SHAPE_BITS_APART:
            return False
        cx, cy = bytes.fromhex(x[16:]), bytes.fromhex(y[16:])
        gaps = [abs(i - j) for i, j in zip(cx, cy)]
        if not gaps or sum(gaps) / len(gaps) > COLOUR_MEAN_APART or max(gaps) > COLOUR_CELL_APART:
            return False
    return True


def as_read(row: VideoRecord, *, known: str, own: VideoRecord | None = None) -> dict:
    """A library record in the shape a fresh read has. `known` says how it was
    recognised: "file" (the same file) or "look" (a re-encoded copy).

    `own`: the file's own row when it is a COPY of `row`. The copy keeps its
    own sound: a dubbed copy carries other words, and audio is never matched
    by how the pictures look."""
    sound = own if own is not None and own.id != row.id else row
    return {"status": "done", "code": row.code, "known": known,
            "frames": row.frames, "seconds": round(row.duration_s or 0.0, 1),
            "has_audio": bool(sound.has_audio), "speech": sound.speech or "", "lang": sound.lang,
            "description": row.description or "", "sheet_name": row.sheet_name, "cached": True}


async def _origin(db, row: VideoRecord) -> VideoRecord:
    if row.same_as:
        root = await db.get(VideoRecord, row.same_as)
        if root is not None:
            return root
    return row


async def find_file(db, sha256: str) -> VideoRecord | None:
    """The record of this exact file, if it has been read before."""
    row = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == sha256))).scalar_one_or_none()
    if row is None:
        return None
    now = datetime.now(timezone.utc)
    root = await _origin(db, row)
    root.times_seen = (root.times_seen or 0) + 1
    root.last_seen_at = now
    return root


async def find_file_row(db, sha256: str) -> tuple[VideoRecord | None, VideoRecord | None]:
    """(this file's own row, the record it answers as) — the same row unless
    the file is a copy of another record."""
    own = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == sha256))).scalar_one_or_none()
    if own is None:
        return None, None
    root = await _origin(db, own)
    root.times_seen = (root.times_seen or 0) + 1
    root.last_seen_at = datetime.now(timezone.utc)
    return own, root


async def find_look(db, fp: str | None, frames: int, seconds: float) -> VideoRecord | None:
    """A record whose stills look the same and whose length is the same."""
    if not fp:
        return None
    rows = (await db.execute(
        select(VideoRecord).where(
            VideoRecord.frames == frames,
            VideoRecord.same_as.is_(None),
            VideoRecord.status == "active",
            VideoRecord.fingerprint.is_not(None),
            VideoRecord.duration_s >= seconds - SECONDS_APART,
            VideoRecord.duration_s <= seconds + SECONDS_APART,
        ).order_by(VideoRecord.created_at).limit(400))).scalars().all()
    for row in rows:
        if same_look(fp, row.fingerprint):
            return row
    return None


async def save(db, *, sha256: str, read: dict, sheet_jpeg: bytes | None, fp: str | None,
               channel: str | None = None, same_as: VideoRecord | None = None,
               described_by: str | None = None) -> VideoRecord:
    """Keep a read for good. `same_as`: this file is a re-encoded copy of that
    record; it is stored so the copy is recognised by its own hash next time."""
    now = datetime.now(timezone.utc)
    row = VideoRecord(
        code=code_for(sha256), sha256=sha256, same_as=same_as.id if same_as else None,
        fingerprint=fp, duration_s=float(read.get("seconds") or 0.0),
        frames=int(read.get("frames") or 1), has_audio=bool(read.get("has_audio")),
        sheet_name=read.get("sheet_name"), sheet_jpeg=None if same_as else sheet_jpeg,
        # a copy keeps the words of ITS OWN sound (never the record's)
        speech=read.get("speech") or None,
        lang=read.get("lang"),
        description=None if same_as else (read.get("description") or None),
        described_by=None if same_as else described_by,
        first_channel=channel, created_at=now, last_seen_at=now)
    db.add(row)
    if same_as is not None:
        same_as.times_seen = (same_as.times_seen or 0) + 1
        same_as.last_seen_at = now
    return row


def restore_sheet(row: VideoRecord, media_dir: str) -> str | None:
    """Make sure the record's stills are on disk (the folder may have been
    cleaned since); the name to serve, or None when the record has none."""
    if not row.sheet_name or not row.sheet_jpeg:
        return row.sheet_name if row.sheet_name and os.path.isfile(os.path.join(media_dir, row.sheet_name)) else None
    path = os.path.join(media_dir, row.sheet_name)
    if not os.path.isfile(path):
        os.makedirs(media_dir, exist_ok=True)
        with open(path, "wb") as f:
            f.write(row.sheet_jpeg)
    return row.sheet_name
