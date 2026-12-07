"""A catalogue photo must show what its product is (owner, 2026-12-07: "Don't
mix up the chasubles with cassocks").

A customer asked for a white garment and Neema sent the hub's "White Cassock"
card, which was correct for the product. But that product's only photo, in
the hub, is a white CHASUBLE, so the customer was shown a chasuble labelled
a cassock. An audit of the 92 vestment photos that day found one more: the
"Shofar Horn" showed a row of stoles. Neema sends a product's own photos as
they are; nothing checked that a photo shows the kind of thing its name says.

The guard, offline and cheap:

  * AUDIT (hourly, leader-only, in the actions loop): each catalogue photo is
    shown ONCE to the vision model with one question: which kind of item is
    the main thing in this picture? The answer is remembered per photo URL
    (hub photo URLs carry a fresh id when a photo is replaced, so a fixed
    photo is a new URL and is checked again). At most `PER_RUN` new photos
    a run.
  * JUDGE (no model): the kind the name says (cassock, chasuble, cope, alb,
    stole, horn…) against the kind the photo shows, by FAMILY, so that a
    cassock photographed with its stole, or a gown read as a cassock, is
    never a mismatch. Only a confident reading of a DIFFERENT family flags a
    photo: a chasuble on a cassock, stoles on a horn. A product whose name
    names no kind we know is never judged.
  * SEND (`live`): a flagged photo is left out of a product card and its
    album; the card shows the next good photo, or goes out without one.
  * TELL: staff are told once per flagged photo, with the fix to make in the
    hub. `/api/health` carries the list.

`settings.catalog_photo_guard`: "live" (default), "shadow" (audit and tell,
send as before), "off".
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from app.core.config import settings

_log = logging.getLogger("neema.catalog_photo_guard")

READ_TTL = 120 * 24 * 3600        # one reading per photo URL, kept four months
PER_RUN = 40                      # new photos read per hourly run
FLAGGED_KEY = "catphoto:flagged"  # hash: photo url → json {slug, name, photo, shows, expected}
ALERTED_KEY = "catphoto:alerted"  # set of photo urls staff were told about
CHECKED_KEY = "catphoto:checked"  # count of photos with a reading (health)

# ── what a name says, what a photo shows ─────────────────────────────────────

# The kinds the vision model may answer with, each in its family.
KIND_FAMILY = {
    "cassock": "robe", "gown": "robe", "alb": "robe", "surplice": "robe", "dress": "robe",
    "chasuble": "overlay", "cope": "overlay",
    "stole": "stole",
    "belt": "belt",
    "shirt": "shirt",
    "collar": "collar",
    "headwear": "headwear",
    "shawl": "shawl",
    "horn": "horn",
    "staff": "staff",
    "trousers": "trousers",
}
KINDS = tuple(KIND_FAMILY) + ("other",)

# Words in a product NAME → the family it promises. Longer phrases first, so
# "usher belt" (a sash, worn like a stole) is not read as a cincture belt and
# "collar shirt" is a shirt, not a collar.
_NAME_WORDS: list[tuple[str, str]] = [
    ("usher belt", "stole"), ("collar shirt", "shirt"), ("clergy shirt", "shirt"),
    ("prayer shawl", "shawl"), ("head cover", "headwear"), ("skull cap", "headwear"),
    ("cassock", "robe"), ("cassocks", "robe"), ("gown", "robe"), ("alb", "robe"),
    ("surplice", "robe"), ("dress", "robe"), ("robe", "robe"),
    ("chasuble", "overlay"), ("chasubles", "overlay"), ("cope", "overlay"), ("dalmatic", "overlay"),
    ("stole", "stole"), ("stoles", "stole"), ("sash", "stole"),
    ("cincture", "belt"), ("belt", "belt"), ("rope", "belt"),
    ("shirt", "shirt"), ("bib", "shirt"), ("rabat", "shirt"),
    ("collar", "collar"),
    ("mitre", "headwear"), ("miter", "headwear"), ("kitambaa", "headwear"), ("cap", "headwear"),
    ("tallit", "shawl"), ("shawl", "shawl"),
    ("shofar", "horn"), ("horn", "horn"),
    ("crozier", "staff"), ("staff", "staff"), ("shepherd rod", "staff"),
    ("trousers", "trousers"),
]
# What a photo of a family's product may also be read as without being wrong:
# a cassock shown with its stole and belt, a chasuble over an alb, a shirt
# under a collar. Never an overlay for a robe, never a robe for a horn.
_COMPANIONS = {
    "robe": {"stole", "belt", "shirt", "collar"},
    "overlay": {"robe", "stole", "headwear"},
    "stole": {"robe"},
    "belt": {"robe", "stole"},
    "shirt": {"collar", "robe"},
    "collar": {"shirt"},
    "headwear": {"overlay", "robe"},
}


def expected_families(name: str | None) -> set[str]:
    """The families a product's name promises (a set names several)."""
    s = " " + re.sub(r"[^a-z]+", " ", str(name or "").lower()) + " "
    out: set[str] = set()
    for word, fam in _NAME_WORDS:
        if f" {word} " in s:
            out.add(fam)
            s = s.replace(f" {word} ", " ")          # a phrase counts once
    return out


def judge(name: str | None, shows: str | None, conf: str | None) -> bool:
    """True when a photo that shows `shows` cannot be a photo of `name`."""
    expected = expected_families(name)
    fam = KIND_FAMILY.get(str(shows or "").lower())
    if not expected or not fam or str(conf or "").lower() != "high":
        return False
    allowed = set(expected)
    for e in expected:
        allowed |= _COMPANIONS.get(e, set())
    return fam not in allowed


# ── reading a photo ──────────────────────────────────────────────────────────

_SYSTEM = (
    "You look at one product photo from a shop that makes clergy vestments and church "
    "supplies, and say what kind of item is the MAIN subject (the item in focus, in the "
    "centre; ignore items on the stands or racks behind it). Answer with JSON only.")
_ASK = (
    "Which kind is the main item? One of: " + ", ".join(KINDS) + ".\n"
    "- cassock: a fitted ankle-length robe with sleeves, usually buttoned down the front\n"
    "- chasuble: a wide, sleeveless, poncho-like vestment worn over the head, open at the sides\n"
    "- cope: a long semicircular cloak, open at the front, fastened at the chest\n"
    "- alb / surplice: a white robe or a wide-sleeved white over-garment; gown: an academic or "
    "preaching gown with full sleeves; dress: a ladies' clergy dress\n"
    "- stole: a long narrow band or sash (including usher sashes); belt: a cincture belt or rope\n"
    "- shirt: a clergy shirt or bib; collar: a detachable collar; headwear: mitre, cap or head "
    "cover; shawl: a prayer shawl; horn: a shofar; staff: a crozier or rod\n"
    "- other: anything else, or you cannot tell\n"
    'Reply exactly: {"shows": "<kind>", "conf": "high|medium|low"}')
_JSON = re.compile(r"\{.*?\}", re.DOTALL)


def _read_key(url: str) -> str:
    return "catphoto:read:" + hashlib.sha1(url.encode()).hexdigest()


def parse_reading(text: str) -> dict | None:
    m = _JSON.search(text or "")
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    shows = str(d.get("shows") or "").strip().lower()
    conf = str(d.get("conf") or "").strip().lower()
    if shows not in KINDS or conf not in ("high", "medium", "low"):
        return None
    return {"shows": shows, "conf": conf}


async def read_photo(llm, url: str) -> dict | None:
    """The model's one-word reading of the photo at `url`, or None."""
    from app.agent.media import load_image_block
    block = await asyncio.to_thread(load_image_block, url)
    if not block:
        return None
    resp = await llm.complete(system=_SYSTEM, messages=[{"role": "user", "content": [
        block, {"type": "text", "text": _ASK}]}], tools=[])
    return parse_reading(getattr(resp, "text", "") or "")


def _photos(product: dict) -> list[dict]:
    """Each photo of a product: its full URL, the thumbnail cards use, its place."""
    out = []
    for i, im in enumerate(product.get("images") or [], start=1):
        url = im.get("url") or im.get("image_url")
        if url:
            out.append({"url": url, "thumb": im.get("thumb") or im.get("thumbnail_url") or url, "n": i})
    if not out and product.get("image_url"):
        out.append({"url": product["image_url"],
                    "thumb": product.get("thumbnail_url") or product["image_url"], "n": 1})
    return out


def _mode() -> str:
    m = str(getattr(settings, "catalog_photo_guard", "live") or "live").lower()
    return m if m in ("live", "shadow", "off") else "live"


async def audit(redis, catalog: list[dict], llm=None, per_run: int = PER_RUN) -> dict:
    """Read the photos not yet read (at most `per_run`), flag the ones that
    cannot be their product, tell staff about new ones. Never raises."""
    report = {"read": 0, "flagged": [], "skipped": 0}
    if redis is None or _mode() == "off":
        return report
    if llm is None:
        from app.agent.runtime import build_llm
        llm = build_llm(model=(getattr(settings, "photo_check_model", "") or settings.tier2_model_vision
                               or settings.tier2_model), purpose="vision", cache=False)
    budget = per_run
    for p in catalog or []:
        name = p.get("name")
        if not expected_families(name):
            continue
        for ph in _photos(p):
            key = _read_key(ph["url"])
            try:
                cached = await redis.get(key)
            except Exception:
                cached = None
            reading = json.loads(cached) if cached else None
            if reading is None:
                if budget <= 0:
                    report["skipped"] += 1
                    continue
                budget -= 1
                try:
                    reading = await read_photo(llm, ph["url"])
                except Exception as exc:
                    _log.info("catalogue photo not read (%s): %s", p.get("slug"), exc)
                    reading = None
                if reading is None:
                    continue
                report["read"] += 1
                try:
                    await redis.set(key, json.dumps(reading), ex=READ_TTL)
                    await redis.incr(CHECKED_KEY)
                except Exception:
                    pass
            if judge(name, reading.get("shows"), reading.get("conf")):
                row = {"slug": p.get("slug"), "name": name, "photo": ph["n"],
                       "shows": reading["shows"], "expected": sorted(expected_families(name)),
                       "thumb": ph["thumb"], "at": datetime.now(timezone.utc).isoformat()}
                await _flag(redis, ph["url"], row)
                report["flagged"].append(row)
            else:
                try:
                    await redis.hdel(FLAGGED_KEY, ph["url"])   # a reading can clear a flag
                except Exception:
                    pass
    return report


async def _flag(redis, url: str, row: dict) -> None:
    try:
        await redis.hset(FLAGGED_KEY, url, json.dumps(row))
        if not await redis.sadd(ALERTED_KEY, url):
            return                                         # staff already know
    except Exception:
        return
    text = (f"📷 Catalogue photo check: \"{row['name']}\" photo {row['photo']} shows a "
            f"{row['shows']}, not what its name says. "
            + ("Neema will not send it. " if _mode() == "live" else "")
            + f"Fix it in the Hub: Products → {row['name']} → Images.")
    _log.warning("catalogue photo mismatch: %s", text)
    try:
        await redis.publish("ws:channel:agents:all", json.dumps({
            "event": "notification", "type": "catalog_photo",
            "title": "📷 A catalogue photo shows the wrong item", "body": text[:400]}))
    except Exception:
        pass


async def flagged(redis) -> dict[str, dict]:
    """Photo url → its row, for every flagged photo."""
    if redis is None:
        return {}
    try:
        raw = await redis.hgetall(FLAGGED_KEY) or {}
    except Exception:
        return {}
    out = {}
    for k, v in raw.items():
        k = k.decode() if isinstance(k, bytes) else k
        try:
            out[k] = json.loads(v)
        except (TypeError, ValueError):
            continue
    return out


async def clean_photos(redis, product: dict) -> tuple[str | None, list[str]]:
    """(card photo, gallery) for a product with its flagged photos left out —
    what the product card sends. Unchanged unless the guard is live."""
    photos = _photos(product)
    card = product.get("thumbnail_url") or product.get("image_url")
    gallery = [ph["url"] for ph in photos]
    if _mode() != "live" or not photos:
        return card, gallery
    bad = await flagged(redis)
    if not bad:
        return card, gallery
    good = [ph for ph in photos if ph["url"] not in bad]
    if len(good) == len(photos):
        return card, gallery
    _log.info("catalogue photo guard: %s sent without %d flagged photo(s)",
              product.get("slug"), len(photos) - len(good))
    return (good[0]["thumb"] if good else None), [ph["url"] for ph in good]


async def health_view(redis) -> dict:
    bad = await flagged(redis)
    try:
        checked = int(await redis.get(CHECKED_KEY) or 0) if redis is not None else 0
    except Exception:
        checked = 0
    return {"mode": _mode(), "photos_read": checked,
            "flagged": [{"product": r.get("name"), "slug": r.get("slug"), "photo": r.get("photo"),
                         "shows": r.get("shows")} for r in bad.values()]}
