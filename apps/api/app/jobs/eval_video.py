"""A CUSTOMER'S VIDEO, with the model in the loop (owner, 2026-12-14: "Continue
with the model check development, a few of your real product clips and one
real video").

Neema used to answer every video with "I can't open videos from my side". She
now reads a video as stills plus sound and keeps what she learnt in the video
library. This job checks, with the real model, that she actually SEES it:

  first message   a clip of one of OUR OWN products (built here from the real
                  catalogue photo: a slow push-in, as a phone reel frames it)
                  with a question that names nothing: "How much is this one?"
                  → the video is read once (stills, a description by the light
                    model), the stills ride in the turn, and the reply must
                    name the product and must not say it cannot open videos
                    or ask for a photo.
  second message  the SAME file again
                  → it must come from the library record: nothing is cut,
                    heard or described again, NO picture is sent to the model,
                    and the reply must still be about that product.

It also checks, with no model, what the library takes for "the same video":
every clip against a re-compressed copy of itself, and every product against
every other.

The clips have no sound: the listen is the voice-note engine, already covered
by its own tests. Nothing reaches a customer or the hub: throwaway contacts on
a local throwaway database, and the tools that send or create are recorders.

    python -m app.jobs.eval_video --out video-eval.json [--max-usd 1.5] [--only tray]
    python -m app.jobs.eval_video --dry          # the plumbing only, no model, no spend
"""
from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone

CATALOG_URL = "https://neema.bethanyhouse.co.ke/api/public/catalog?ccy=KES"
CONTACT_BASE = "1555000988"            # throwaway US numbers (the 555 exchange)

# Products whose catalogue photo is their own (several share one photo: no
# picture can tell those apart, and they are not asked here). `named`: every
# pattern must appear in the reply for it to count as the right product.
CASES = [
    # "communion tray", not just "tray": the first run (14 Dec) answered the
    # golden communion tray with "Gold bread tray" and a looser pattern passed it.
    {"slug": "golden-communion-tray", "named": [r"\bcommunion trays?\b", r"\bgold(en)?\b"]},
    {"slug": "silver-communion-tray", "named": [r"\bcommunion trays?\b", r"\bsilver\b"]},
    {"slug": "chalice-cup-gold-coated-stainless-steel", "named": [r"\bchalices?\b"]},
    {"slug": "refiller-silver-kettle", "named": [r"\b(kettle|refiller)s?\b"]},
    {"slug": "gold-bread-tray", "named": [r"\bbread\b", r"\btrays?\b"]},
    {"slug": "double-stacked-silver-tray-set", "named": [r"\btrays?\b", r"\b(stack(ed)?|double|set|tier)\w*\b"]},
]
FIRST = "How much is this one?"
AGAIN = "Is this one available now?"

CANT_OPEN = re.compile(
    r"can(?:no|')?t (?:open|view|watch|see|play)|unable to (?:open|view|watch|see|play)|"
    r"could(?: not|n't) (?:open|view|watch|see|play)|not able to (?:open|view|watch|see)", re.I)
ASKS_PHOTO = re.compile(
    r"send (?:me |us )?(?:a |the )?(?:clear )?(?:photo|picture|image|screenshot)|"
    r"share (?:a |the )?(?:photo|picture|image)|describe (?:the item|it|what)", re.I)


def clip_args(photo: str, dst: str) -> list[str]:
    """A 6-second push-in on a product photo, square, as a phone reel."""
    vf = ("scale=1280:1280:force_original_aspect_ratio=decrease,"
          "pad=1280:1280:(ow-iw)/2:(oh-ih)/2:white,"
          "zoompan=z='min(zoom+0.0012,1.18)':d=150:s=720x720:fps=25")
    return ["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", photo, "-t", "6", "-vf", vf,
            "-c:v", "libx264", "-pix_fmt", "yuv420p", dst]


def copy_args(clip: str, dst: str) -> list[str]:
    """The copy a customer sends back: smaller, compressed harder, a shade brighter."""
    return ["ffmpeg", "-y", "-v", "error", "-i", clip, "-vf", "scale=480:-2,eq=brightness=0.03",
            "-c:v", "libx264", "-crf", "33", dst]


def check_first(case: dict, read: dict, media: dict | None, reply: str) -> list[str]:
    out = []
    if read.get("status") != "done":
        return [f"the video was not read: {read.get('status')}"]
    if read.get("known"):
        out.append(f"a first read came from the record ({read['known']})")
    if not (media and media.get("type") == "image"):
        out.append("no stills rode in the turn")
    out += check_reply(case, reply)
    return out


def check_again(case: dict, read: dict, media: dict | None, reply: str, described: bool) -> list[str]:
    out = []
    if read.get("known") != "file":
        out.append(f"the same file was not answered from its record (known={read.get('known')})")
    if described and media is not None:
        out.append("a picture was sent to the model again for a video on record")
    out += check_reply(case, reply)
    return out


def check_reply(case: dict, reply: str) -> list[str]:
    out = []
    if not (reply or "").strip():
        return ["no reply"]
    if CANT_OPEN.search(reply):
        out.append("said it cannot open the video")
    if ASKS_PHOTO.search(reply):
        out.append("asked for a photo or a description")
    missing = [p for p in case["named"] if not re.search(p, reply, re.I)]
    if missing:
        out.append("did not name the product (missing " + ", ".join(missing) + ")")
    return out


def looks(prints: dict[str, tuple[str | None, str | None]]) -> dict:
    """What the library takes for the same video, over every clip built."""
    from app.services import video_library as lib
    own = [n for n, (a, b) in prints.items() if lib.same_look(a, b)]
    cross = [[x, y] for x, y in itertools.combinations(sorted(prints), 2)
             if lib.same_look(prints[x][0], prints[y][0])]
    return {"clips": len(prints), "copy_recognised": len(own),
            "copy_missed": sorted(set(prints) - set(own)),
            "different_products_matched": cross}


def _local_db_only() -> None:
    from app.core.config import settings
    url = str(getattr(settings, "database_url", "") or "")
    if not re.search(r"@(?:127\.0\.0\.1|localhost)[:/]", url):
        raise SystemExit("eval_video runs against a local throwaway database only "
                         "(DATABASE_URL must point at 127.0.0.1 or localhost).")


class _Recorder:
    """The stand-in for --dry: what the model WOULD have been sent, no spend."""
    def __init__(self, text: str):
        self.text, self.calls = text, []
        self.purpose = "job:eval"

    async def complete(self, *, system, messages, tools, tool_choice=None):
        from app.agent.llm import LLMResponse
        self.calls.append(messages)
        return LLMResponse(assistant_content=[{"type": "text", "text": self.text}], text=self.text)


def _last_user_has_image(messages: list[dict]) -> bool:
    for m in reversed(messages or []):
        if m.get("role") == "user":
            c = m.get("content")
            return isinstance(c, list) and any(isinstance(b, dict) and b.get("type") == "image" for b in c)
    return False


async def _fetch_catalog(url: str) -> list[dict]:
    import httpx
    async with httpx.AsyncClient(timeout=40, follow_redirects=True) as client:
        body = (await client.get(url)).json()
    return body if isinstance(body, list) else (body.get("items") or body.get("products") or [])


async def run(out_path: str | None = None, *, max_usd: float = 1.5, only: str | None = None,
              dry: bool = False, catalog_url: str = CATALOG_URL, photos_dir: str | None = None) -> dict:
    _local_db_only()
    import httpx
    import redis.asyncio as aioredis
    import app.main  # noqa: F401 — registers the models
    from app.agent import media, tools as _t
    from app.agent.runtime import build_llm, run_turn
    from app.core.config import settings
    from app.database import AsyncSessionLocal
    from app.jobs.agent_eval import _cleanup_contacts
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services import ai_budget, video_frames as vf, video_library as lib, video_notes as vn
    from app.services.messaging import provision_user

    redis = aioredis.from_url(settings.redis_url)
    ai_budget.attach(redis)
    os.makedirs(media.MEDIA_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%H%M%S")
    work = os.path.join(media.MEDIA_DIR, f"evalvideo-{stamp}")
    os.makedirs(work, exist_ok=True)

    # ── the clips, from our own catalogue photos ────────────────────────────
    cases = [c for c in CASES if not only or only in c["slug"]]
    if photos_dir:
        every = {n: os.path.join(photos_dir, n) for n in sorted(os.listdir(photos_dir))}
    else:
        items = await _fetch_catalog(catalog_url)
        urls = {i["slug"]: i.get("image_url") for i in items if i.get("slug") and i.get("image_url")}
        every = {}
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            for slug, u in urls.items():
                try:
                    r = await client.get(u)
                    if r.is_success and r.content:
                        p = os.path.join(work, f"photo-{slug}")
                        with open(p, "wb") as fh:
                            fh.write(r.content)
                        every[slug] = p
                except Exception:
                    continue

    def build(slug: str, photo: str) -> tuple[str, str] | None:
        clip, copy = os.path.join(work, f"{slug}.mp4"), os.path.join(work, f"{slug}.copy.mp4")
        if subprocess.run(clip_args(photo, clip), capture_output=True).returncode:
            return None
        subprocess.run(copy_args(clip, copy), capture_output=True)
        return clip, copy

    # ── what the library takes for the same video (no model) ────────────────
    prints: dict[str, tuple[str | None, str | None]] = {}
    clips: dict[str, str] = {}
    for slug, photo in every.items():
        built = await asyncio.to_thread(build, slug, photo)
        if not built:
            continue
        clips[slug] = built[0]
        fp = []
        for src in built:
            sheet = src + ".jpg"
            try:
                info = await asyncio.to_thread(vf.contact_sheet, src, sheet)
                with open(sheet, "rb") as fh:
                    fp.append(lib.fingerprint(fh.read(), int(info["frames"])))
            except Exception:
                fp.append(None)
        prints[slug] = (fp[0], fp[1])
    look = looks(prints)
    print(f"LOOKS    {look['copy_recognised']}/{look['clips']} clips recognised from a re-compressed copy; "
          f"{len(look['different_products_matched'])} pair(s) of different products matched: "
          f"{json.dumps(look['different_products_matched'])}")

    # ── recorders for what would reach a customer or the hub ────────────────
    saved = {n: _t._HANDLERS[n] for n in ("create_order", "send_product_cards", "send_measurement_guide")
             if n in _t._HANDLERS}

    async def recorder(args: dict, ctx) -> dict:
        return {"ok": True, "sandbox": True, "sent": 0, "note": "eval sandbox — nothing sent or created"}
    for n in saved:
        _t._HANDLERS[n] = recorder

    real_describe = vn.describe
    dry_llm = _Recorder("(dry run: no model was called)")
    if dry:
        async def describe(sheet_path):
            return "dry run: a product on a plain background", "dry-run"
        vn.describe = describe

    record: dict = {"started": datetime.now(timezone.utc).isoformat(), "dry": dry,
                    "models": {"producer": settings.tier2_model, "light": settings.tier2_model_light},
                    "max_usd": max_usd, "looks": look, "cases": []}
    spent0 = await ai_budget.spent_today(redis)
    contacts = [f"{CONTACT_BASE}{i:02d}" for i in range(len(cases))]
    await _cleanup_contacts(redis, contacts)
    try:
        for idx, case in enumerate(cases):
            spent = (await ai_budget.spent_today(redis)) - spent0
            if spent >= max_usd:
                print(f"[STOP] the run's limit of ${max_usd:.2f} is reached (${spent:.2f} spent); "
                      f"{len(cases) - idx} case(s) not run")
                record["stopped_at_usd"] = round(spent, 4)
                break
            slug, contact = case["slug"], contacts[idx]
            clip = clips.get(slug)
            if not clip:
                record["cases"].append({"slug": slug, "failures": ["no clip could be built (no catalogue photo)"]})
                print(f"[FAIL] {slug} ← no clip could be built")
                continue
            owner = vn.owner_of("whatsapp", contact)
            async with AsyncSessionLocal() as db:
                await provision_user(db, contact)
                await db.commit()
            result = {"slug": slug, "turns": []}
            described = False
            for label, text in (("first", FIRST), ("again", AGAIN)):
                async with AsyncSessionLocal() as db:
                    row = Message(wa_id=contact, channel="whatsapp", direction=MsgDirection.inbound,
                                  sender=MsgSender.user, media_type="video", text=text)
                    db.add(row)
                    await db.commit()
                    mid = str(row.id)
                t0 = time.monotonic()
                read = await vn.interpret(uuid.UUID(mid), path=clip, owner=owner, redis=redis)
                turn_text, turn_media = await vn.resolve(f"{text}\n{vn.token(mid)}", None,
                                                         channel="whatsapp", key=contact, redis=redis,
                                                         wait_seconds=5)
                facts: dict = {}
                error, reply = None, ""
                llm = dry_llm if dry else build_llm(purpose="job:eval")
                try:
                    async with AsyncSessionLocal() as db:
                        reply = await run_turn(db, redis, contact, turn_text, llm, media=turn_media,
                                               inbound_ids=[mid], turn_facts=facts) or ""
                except Exception as exc:                 # a crash is a result, not a stop
                    error = f"{type(exc).__name__}: {exc}"[:300]
                async with AsyncSessionLocal() as db:
                    if reply:
                        db.add(Message(wa_id=contact, channel="whatsapp", direction=MsgDirection.outbound,
                                       sender=MsgSender.ai, text=reply))
                        await db.commit()
                if label == "first":
                    described = bool(read.get("description"))
                    failures = check_first(case, read, turn_media, reply)
                else:
                    failures = check_again(case, read, turn_media, reply, described)
                if dry:
                    # no model: only the plumbing counts
                    failures = [f for f in failures if "did not name" not in f]
                    saw = _last_user_has_image(dry_llm.calls[-1]) if dry_llm.calls else False
                    if label == "first" and not saw:
                        failures.append("the model's message carried no picture")
                    if label == "again" and described and saw:
                        failures.append("the model's message carried a picture for a video on record")
                if error:
                    failures.append(f"crashed: {error}")
                usage = facts.get("usage") or {}
                result["turns"].append({
                    "turn": label, "customer": text, "line": turn_text.split("\n")[-1][:700],
                    "picture_sent": bool(turn_media), "read": {k: read.get(k) for k in
                                                               ("status", "code", "known", "frames", "seconds",
                                                                "description")},
                    "reply": reply,
                    # with what was asked of each tool: the first run kept only the
                    # names, and why a product was missed could not be read off it
                    "tools": [{"tool": e.get("tool"), "input": e.get("input"),
                               "found": [r.get("name") for r in ((e.get("out") or {}).get("results") or [])][:8]
                               if isinstance(e.get("out"), dict) else None}
                              for e in (facts.get("tools") or [])],
                    "review": facts.get("review"),
                    "usage": {k: int(usage.get(k) or 0) for k in
                              ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")},
                    "latency_s": round(time.monotonic() - t0, 2), "failures": failures})
                mark = "ok " if not failures else "FAIL"
                print(f"[{mark}] {slug} · {label}" + (f"  ← {'; '.join(failures)}" if failures else ""))
                print(f"       LINE: {turn_text.splitlines()[-1][:300]}")
                print(f"       US:   {reply or '(nothing)'}")
            result["failures"] = [f for t in result["turns"] for f in t["failures"]]
            record["cases"].append(result)
    finally:
        vn.describe = real_describe
        for n, fn in saved.items():
            _t._HANDLERS[n] = fn
        try:
            await _cleanup_contacts(redis, contacts)
        except Exception:
            pass
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    spent = (await ai_budget.spent_today(redis)) - spent0
    try:
        await redis.aclose()
    except Exception:
        pass
    done = [c for c in record["cases"] if c.get("turns")]
    first_ok = sum(1 for c in done if not c["turns"][0]["failures"])
    again_ok = sum(1 for c in done if len(c["turns"]) > 1 and not c["turns"][1]["failures"])
    record["finished"] = datetime.now(timezone.utc).isoformat()
    record["summary"] = {"cases": len(done), "first_read_ok": first_ok, "from_record_ok": again_ok,
                         "spent_usd": round(spent, 4)}
    print(f"\nSUMMARY  first read {first_ok}/{len(done)} · same video from its record {again_ok}/{len(done)} · "
          f"spent ${spent:.4f} of ${max_usd:.2f}")
    if out_path:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, ensure_ascii=False, indent=1)
        print(f"written {out_path}")
    return record


def main() -> None:
    ap = argparse.ArgumentParser(description="A customer's video with the model in the loop")
    ap.add_argument("--out", help="write the run record (JSON) here")
    ap.add_argument("--max-usd", type=float, default=1.5, help="stop starting cases once this much is spent")
    ap.add_argument("--only", help="run only cases whose product slug contains this")
    ap.add_argument("--dry", action="store_true", help="no model: check the plumbing only")
    ap.add_argument("--photos", help="a folder of product photos named by slug (instead of the catalogue)")
    args = ap.parse_args()
    rec = asyncio.run(run(args.out, max_usd=args.max_usd, only=args.only, dry=args.dry, photos_dir=args.photos))
    bad = [c for c in rec["cases"] if c.get("failures")]
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
