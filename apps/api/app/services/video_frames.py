"""Stills and sound out of a customer's video (owner, 2026-12-14).

A video is read as the two things Neema already understands: a PICTURE and
WORDS. A few stills, evenly spaced, are tiled into one image (one picture
costs what one photo costs, however long the video), and the sound of the
first minute is cut out for the voice-note engine when there is any.

Only ffmpeg/ffprobe, which the image already carries for video_convert and
audio_convert. Everything here is blocking: call it through asyncio.to_thread.
Nothing here talks to a model.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess

_log = logging.getLogger("neema.video")

FRAMES = 4                 # stills per video, tiled 2 x 2
CELL_WIDTH = 512           # each still's width in the sheet
TIMEOUT = 40               # seconds any one ffmpeg run may take
# Quieter than this throughout is a video with no sound worth hearing.
SILENT_MEAN_DB = -45.0
SILENT_PEAK_DB = -30.0


class VideoError(Exception):
    """The file could not be read as a video. `reason` is one short word."""
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _run(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, capture_output=True, timeout=TIMEOUT, check=False)
    except FileNotFoundError as exc:
        raise VideoError("no_ffmpeg") from exc
    except subprocess.TimeoutExpired as exc:
        raise VideoError("timeout") from exc


def probe_args(src: str) -> list[str]:
    return ["ffprobe", "-v", "error", "-show_entries",
            "format=duration:stream=codec_type,duration", "-of", "json", src]


def parse_probe(out: str) -> dict:
    """{"duration": seconds, "has_video": bool, "has_audio": bool} from ffprobe's JSON."""
    try:
        data = json.loads(out or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    kinds = {s.get("codec_type") for s in streams}

    def _f(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return 0.0
    duration = _f((data.get("format") or {}).get("duration"))
    if duration <= 0:
        duration = max([_f(s.get("duration")) for s in streams] or [0.0])
    return {"duration": duration, "has_video": "video" in kinds, "has_audio": "audio" in kinds}


def probe(src: str) -> dict:
    r = _run(probe_args(src))
    info = parse_probe(r.stdout.decode("utf-8", "replace"))
    if r.returncode != 0 or not info["has_video"]:
        raise VideoError("not_a_video")
    return info


def plan(duration: float, max_seconds: float) -> tuple[float, int]:
    """(seconds read, stills taken). A clip too short to differ across four
    stills gives one; nothing is read past `max_seconds`."""
    used = max(0.1, min(float(duration or 0.0) or max_seconds, float(max_seconds)))
    return used, (FRAMES if used >= 2.0 else 1)


def sheet_args(src: str, dst: str, used: float, frames: int) -> list[str]:
    """One JPEG: `frames` stills spread evenly over the first `used` seconds."""
    grid = "2x2" if frames > 1 else "1x1"
    vf = f"fps={frames}/{used:.3f},scale={CELL_WIDTH}:-2,tile={grid}"
    return ["ffmpeg", "-y", "-v", "error", "-t", f"{used:.3f}", "-i", src,
            "-an", "-vf", vf, "-frames:v", "1", "-q:v", "4", dst]


def contact_sheet(src: str, dst: str, *, max_seconds: float = 60.0) -> dict:
    """Write the stills sheet to `dst`. Returns {"frames", "seconds", "has_audio"}."""
    info = probe(src)
    used, frames = plan(info["duration"], max_seconds)
    r = _run(sheet_args(src, dst, used, frames))
    import os
    if r.returncode != 0 or not os.path.isfile(dst) or os.path.getsize(dst) <= 0:
        _log.info("video stills failed: %s", r.stderr.decode("utf-8", "replace")[-300:])
        raise VideoError("no_stills")
    return {"frames": frames, "seconds": round(used, 1), "has_audio": info["has_audio"]}


_MEAN_RE = re.compile(r"mean_volume:\s*(-?[\d.]+|-inf)\s*dB")
_PEAK_RE = re.compile(r"max_volume:\s*(-?[\d.]+|-inf)\s*dB")


def parse_volume(stderr: str) -> tuple[float, float]:
    """(mean dB, peak dB) from ffmpeg's volumedetect; silence when absent."""
    def _db(rx):
        m = rx.search(stderr or "")
        if not m or m.group(1) == "-inf":
            return -120.0
        return float(m.group(1))
    return _db(_MEAN_RE), _db(_PEAK_RE)


def is_silent(mean_db: float, peak_db: float) -> bool:
    return mean_db < SILENT_MEAN_DB or peak_db < SILENT_PEAK_DB


def volume_args(src: str, max_seconds: float) -> list[str]:
    return ["ffmpeg", "-v", "info", "-t", f"{max_seconds:.3f}", "-i", src,
            "-vn", "-af", "volumedetect", "-f", "null", "-"]


def audio_args(src: str, dst: str, max_seconds: float) -> list[str]:
    return ["ffmpeg", "-y", "-v", "error", "-t", f"{max_seconds:.3f}", "-i", src,
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "aac", "-b:a", "48k", dst]


def speech_track(src: str, dst: str, *, max_seconds: float = 60.0) -> bool:
    """Cut the first minute's sound to `dst` for the transcriber. False when
    the video has no sound, or none loud enough to be worth a paid listen."""
    import os
    v = _run(volume_args(src, max_seconds))
    if is_silent(*parse_volume(v.stderr.decode("utf-8", "replace"))):
        return False
    r = _run(audio_args(src, dst, max_seconds))
    return r.returncode == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0
