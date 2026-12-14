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

FINISH (owner, 2026-12-14: a customer who chose the gold tray was sent the
silver tray's photos, two of them shelf pictures with gold trays in them).
The same idea, a second question, for goods whose NAME states one finish
(gold, silver, wooden): each of their photos is read once for the finish of
the main item and for any other finish on separate items in the frame. A
photo whose main item is another finish, or which shows two finishes side by
side, is left out of that product's photos. Vestments are not judged here: a
fabric colour is not a finish. Unsure readings keep the photo, and a product
is never left with no photo because of this check.

`settings.catalog_photo_finish`: "shadow" (default: read and record, send as
before, tell nobody), "live" (leave them out and tell staff once), "off".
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


# ── finish: gold is not silver ───────────────────────────────────────────────

FINISH_PER_RUN = 20                              # new photos read per hourly run
FINISH_FLAGGED_KEY = "catphoto:finish_flagged"   # hash: photo url → json row
FINISH_ALERTED_KEY = "catphoto:finish_alerted"   # set of photo urls staff were told about
FINISH_CHECKED_KEY = "catphoto:finish_checked"   # count of photos with a finish reading
FINISHES = ("gold", "silver", "wood", "other")
# Words in a product NAME → the finish it states. Aluminium is a white metal:
# in a photo it reads as silver.
_FINISH_WORDS = (("golden", "gold"), ("gold", "gold"), ("silver", "silver"),
                 ("aluminium", "silver"), ("aluminum", "silver"),
                 ("wooden", "wood"), ("wood", "wood"))


def expected_finish(name: str | None) -> str | None:
    """The ONE finish a product's name states. None for a vestment (a fabric
    colour is not a finish), for a name that states no finish, and for a name
    that states two (a set that holds both is not judged)."""
    if expected_families(name):
        return None
    words = set(re.sub(r"[^a-z]+", " ", str(name or "").lower()).split())
    found = {fin for word, fin in _FINISH_WORDS if word in words}
    return found.pop() if len(found) == 1 else None


_FINISH_SYSTEM = ("You look at one product photo from a shop that sells church supplies and say "
                  "what finish the items in it have. Answer with JSON only.")
_FINISH_ASK = (
    "1. main: the finish of the MAIN item (the one in focus, in front): gold, silver, wood or "
    "other. gold = a yellow or gold-coloured metal. silver = a white metal: silver, steel, "
    "chrome, aluminium. wood = wooden. Judge the body of the item, not its handle, knob, trim "
    "or what it holds.\n"
    "2. also: the finishes of OTHER, SEPARATE items of the same sort that a customer would "
    "plainly notice in the picture (for example stacks of gold trays beside a silver tray). "
    "Leave out the shop's logo or watermark, printed words, the backdrop, reflections, and "
    "small or blurred things far behind. An empty list when there are none.\n"
    'Reply exactly: {"main": "gold|silver|wood|other", "also": [], "conf": "high|medium|low"}')


def _finish_key(url: str) -> str:
    return "catphoto:finish:" + hashlib.sha1(url.encode()).hexdigest()


def parse_finish(text: str) -> dict | None:
    m = _JSON.search(text or "")
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    main = str(d.get("main") or "").strip().lower()
    conf = str(d.get("conf") or "").strip().lower()
    if main not in FINISHES or conf not in ("high", "medium", "low"):
        return None
    also = d.get("also") if isinstance(d.get("also"), list) else []
    also = sorted({str(a).strip().lower() for a in also} & (set(FINISHES) - {"other", main}))
    return {"main": main, "also": also, "conf": conf}


def judge_finish(name: str | None, reading: dict | None) -> str | None:
    """Why a photo should not be sent as `name`: "wrong_finish" (its main item
    is another finish), "mixed" (another finish stands beside it), or None.
    Only a confident reading decides; anything unsure keeps the photo."""
    want = expected_finish(name)
    if not want or not reading or str(reading.get("conf") or "").lower() != "high":
        return None
    main = reading.get("main")
    if main in ("gold", "silver", "wood") and main != want:
        return "wrong_finish"
    if main == want and any(f != want for f in (reading.get("also") or [])):
        return "mixed"
    return None


def _finish_mode() -> str:
    m = str(getattr(settings, "catalog_photo_finish", "shadow") or "shadow").lower()
    return m if m in ("live", "shadow", "off") else "shadow"


async def read_finish(llm, url: str) -> dict | None:
    from app.agent.media import load_image_block
    block = await asyncio.to_thread(load_image_block, url)
    if not block:
        return None
    resp = await llm.complete(system=_FINISH_SYSTEM, messages=[{"role": "user", "content": [
        block, {"type": "text", "text": _FINISH_ASK}]}], tools=[])
    return parse_finish(getattr(resp, "text", "") or "")


async def audit_finish(redis, catalog: list[dict], llm=None, per_run: int = FINISH_PER_RUN) -> dict:
    """Read the finish of the photos not yet read (at most `per_run`), for
    products whose name states one finish; record the ones that should not be
    sent under that name. Never raises."""
    report = {"read": 0, "flagged": [], "skipped": 0}
    if redis is None or _finish_mode() == "off":
        return report
    budget = per_run
    for p in catalog or []:
        name = p.get("name")
        want = expected_finish(name)
        if not want:
            continue
        for ph in _photos(p):
            key = _finish_key(ph["url"])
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
                if llm is None:
                    from app.agent.runtime import build_llm
                    llm = build_llm(model=(getattr(settings, "photo_check_model", "")
                                           or settings.tier2_model_vision or settings.tier2_model),
                                    purpose="vision", cache=False)
                try:
                    reading = await read_finish(llm, ph["url"])
                except Exception as exc:
                    _log.info("catalogue photo finish not read (%s): %s", p.get("slug"), exc)
                    reading = None
                if reading is None:
                    continue
                report["read"] += 1
                try:
                    await redis.set(key, json.dumps(reading), ex=READ_TTL)
                    await redis.incr(FINISH_CHECKED_KEY)
                except Exception:
                    pass
            why = judge_finish(name, reading)
            if why:
                row = {"slug": p.get("slug"), "name": name, "photo": ph["n"], "why": why,
                       "expected": want, "main": reading.get("main"),
                       "also": reading.get("also") or [], "thumb": ph["thumb"],
                       "at": datetime.now(timezone.utc).isoformat()}
                await _flag_finish(redis, ph["url"], row)
                report["flagged"].append(row)
            else:
                try:
                    await redis.hdel(FINISH_FLAGGED_KEY, ph["url"])
                except Exception:
                    pass
    return report


def finish_words(row: dict) -> str:
    """One flagged photo, in plain words."""
    if row.get("why") == "mixed":
        other = " and ".join(row.get("also") or []) or "another finish"
        return (f"\"{row.get('name')}\" photo {row.get('photo')} also shows {other} items "
                f"beside the {row.get('expected')} one")
    return (f"\"{row.get('name')}\" photo {row.get('photo')} shows a {row.get('main')} item, "
            f"not {row.get('expected')}")


async def _flag_finish(redis, url: str, row: dict) -> None:
    try:
        await redis.hset(FINISH_FLAGGED_KEY, url, json.dumps(row))
        if _finish_mode() != "live":
            return                                         # shadow: recorded, nobody told
        if not await redis.sadd(FINISH_ALERTED_KEY, url):
            return                                         # staff already know
    except Exception:
        return
    text = (f"📷 Catalogue photo check: {finish_words(row)}. Neema will not send it. "
            f"Fix it in the Hub: Products → {row['name']} → Images.")
    _log.warning("catalogue photo finish: %s", text)
    try:
        await redis.publish("ws:channel:agents:all", json.dumps({
            "event": "notification", "type": "catalog_photo",
            "title": "📷 A catalogue photo shows another finish", "body": text[:400]}))
    except Exception:
        pass


async def finish_flagged(redis) -> dict[str, dict]:
    """Photo url → its row, for every photo recorded as the wrong or a mixed finish."""
    if redis is None:
        return {}
    try:
        raw = await redis.hgetall(FINISH_FLAGGED_KEY) or {}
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
    what the product card sends, in the hub's own order (primary first).
    Unchanged unless a guard is live."""
    photos = _photos(product)
    card = product.get("thumbnail_url") or product.get("image_url")
    gallery = [ph["url"] for ph in photos]
    if not photos:
        return card, gallery
    good = photos
    if _mode() == "live":
        bad = await flagged(redis)
        good = [ph for ph in good if ph["url"] not in bad]
    if good and _finish_mode() == "live" and expected_finish(product.get("name")):
        off = await finish_flagged(redis)
        right = [ph for ph in good if ph["url"] not in off]
        if right:                       # never left with no photo by the finish check
            good = right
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
    off = await finish_flagged(redis)
    try:
        fin = int(await redis.get(FINISH_CHECKED_KEY) or 0) if redis is not None else 0
    except Exception:
        fin = 0
    return {"mode": _mode(), "photos_read": checked,
            "flagged": [{"product": r.get("name"), "slug": r.get("slug"), "photo": r.get("photo"),
                         "shows": r.get("shows")} for r in bad.values()],
            "finish": {"mode": _finish_mode(), "photos_read": fin,
                       "flagged": [{"product": r.get("name"), "slug": r.get("slug"),
                                    "photo": r.get("photo"), "why": r.get("why"),
                                    "main": r.get("main"), "also": r.get("also") or []}
                                   for r in off.values()]}}
