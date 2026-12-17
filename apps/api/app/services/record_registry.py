"""Staff's side of the durable records: register a reel, link it to exact Hub
variants, approve what it shows, record where it was published, run
campaigns, confirm quotes, retire or remove (owner, 2026-12-14).

Every change is one revision row (who, when, before, after) and one bump of
the record generation (services/product_records.bump), so a correction
reaches the comment, shared-link and inbound-message paths together. Nothing
here calls a model: registering a reel costs nothing.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import uuid
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import delete, select

from app.models.product_record import (CheckoutQuoteLink, CustomerQuote, RecordRevision, SalesCampaign, VideoEvidence,
                                       VideoMatchCandidate, VideoProductLink, VideoPublication,
                                       VideoSighting)
from app.models.video_record import VideoRecord
from app.services import product_records as pr

_log = logging.getLogger("neema.records")

EVIDENCE_KINDS = ("metadata", "onscreen_text", "speech", "visual")


class RecordError(ValueError):
    """A request staff must correct (HTTP 422/409 at the router)."""

    def __init__(self, message: str, *, status: int = 422, extra: dict | None = None):
        super().__init__(message)
        self.status, self.extra = status, extra or {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _video_state(v: VideoRecord) -> dict:
    return {"code": v.code, "origin": v.origin, "status": v.status, "title": v.title,
            "approved_description": v.approved_description,
            "verified_at": pr._iso(v.verified_at), "verified_by": v.verified_by,
            "revision": int(v.revision or 0)}


async def _audit(db, entity: str, entity_id, revision: int, action: str, actor: str | None,
                 before: dict | None, after: dict | None) -> None:
    db.add(RecordRevision(entity=entity, entity_id=entity_id, revision=int(revision or 0),
                          action=action, actor=actor, at=_now(), before=before, after=after))


async def _commit(db, redis) -> None:
    await db.commit()
    await pr.bump(redis)


# ── the video ────────────────────────────────────────────────────────────────

async def video_by_code(db, code: str) -> VideoRecord:
    row = (await db.execute(select(VideoRecord).where(
        VideoRecord.code == (code or "").upper()))).scalar_one_or_none()
    if row is None:
        raise RecordError(f"no video {code!r} in the library", status=404)
    return row


async def register_file(db, redis, *, path: str | None = None, sha256: str | None = None,
                        title: str | None = None, actor: str, file_meta: dict | None = None) -> VideoRecord:
    """A reel staff publish (or published). The file's hash is its identity;
    a video already in the library (a customer sent it first) becomes the
    publisher's record — its customer-derived words are not carried over as
    the approved description."""
    if path:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        sha256 = h.hexdigest()
    if not sha256 or len(sha256) != 64:
        raise RecordError("a video file (or its SHA-256) is required")
    meta = dict(file_meta or {})
    if path:
        meta.setdefault("bytes", os.path.getsize(path))
        try:
            from app.services import video_frames as vf
            info = vf.probe(path)
            meta.update({"seconds": round(float(info.get("duration") or 0.0), 2),
                         "has_audio": bool(info.get("has_audio"))})
        except Exception as exc:
            raise RecordError(f"that file could not be opened as a video ({exc})")
    stills = _stills(path, sha256) if path else None
    row = (await db.execute(select(VideoRecord).where(VideoRecord.sha256 == sha256))).scalar_one_or_none()
    now = _now()
    if row is None:
        row = VideoRecord(code=pr_code(sha256), sha256=sha256, origin=pr.PUBLISHER, status="active",
                          duration_s=float(meta.get("seconds") or 0.0), frames=1,
                          has_audio=bool(meta.get("has_audio")), title=(title or None),
                          file_meta=meta or None, first_channel="publisher",
                          created_at=now, last_seen_at=now, revision=1, times_seen=0)
        if stills:
            row.sheet_name, row.sheet_jpeg, row.fingerprint, row.frames, row.duration_s = stills
        db.add(row)
        await db.flush()
        await _audit(db, "video", row.id, 1, "registered", actor, None, _video_state(row))
    else:
        before = _video_state(row)
        if row.status == "removed":
            raise RecordError(f"{row.code} was removed; it cannot be registered again", status=409)
        row.origin = pr.PUBLISHER
        row.status = "active"
        row.title = title or row.title
        row.file_meta = {**(row.file_meta or {}), **meta} or None
        if stills and not row.fingerprint:
            row.sheet_name, row.sheet_jpeg, row.fingerprint, row.frames, row.duration_s = stills
        row.revision = int(row.revision or 0) + 1
        await _audit(db, "video", row.id, row.revision, "registered", actor, before, _video_state(row))
    await _commit(db, redis)
    return row


def _stills(path: str, sha256: str):
    """The reel's stills and look, made on our own machine (ffmpeg, no
    charge), so an edited copy a customer sends can be offered for review."""
    try:
        from app.routers.media import MEDIA_DIR
        from app.services import video_frames as vf, video_library as lib
        from app.core.config import settings
        os.makedirs(MEDIA_DIR, exist_ok=True)
        name = f"video_stills_{sha256[:32]}.jpg"
        dst = os.path.join(MEDIA_DIR, name)
        info = vf.contact_sheet(path, dst, max_seconds=float(settings.video_read_max_seconds))
        with open(dst, "rb") as f:
            jpeg = f.read()
        frames = int(info["frames"])
        return name, jpeg, lib.fingerprint(jpeg, frames), frames, float(info["seconds"])
    except Exception as exc:
        _log.info("reel stills not made: %s", exc)
        return None


def pr_code(sha256: str) -> str:
    from app.services.video_library import code_for
    return code_for(sha256)


def resolve_variant(catalog: list[dict], product: str, variant_sku: str | None) -> tuple[dict, dict | None]:
    """The exact Hub row (and variant) staff picked. A product with variants
    needs its variant: "the silver tray" is not a price until the size is."""
    from app.agent.tools import _match_product, _product_candidates
    q = (product or "").strip()
    if not q:
        raise RecordError("each link needs a product")
    hit = next((p for p in catalog if str(p.get("hub_product_id") or "") == q
                or (p.get("slug") or "").lower() == q.lower()
                or (p.get("name") or "").strip().lower() == q.lower()), None)
    if hit is None and variant_sku:
        hit = next((p for p in catalog for v in (p.get("variants") or [])
                    if (v.get("sku") or "") == variant_sku), None)
    if hit is None:
        hit = _match_product(q, catalog)
    if hit is None:
        could = [p.get("name") for p in _product_candidates(q, catalog)][:8]
        raise RecordError(f"no single Hub product matches {q!r}", status=409 if could else 404,
                          extra={"could_be": could})
    variants = hit.get("variants") or []
    if not variants:
        if variant_sku and variant_sku != (hit.get("sku") or ""):
            raise RecordError(f"{hit.get('name')} has no variant {variant_sku!r}")
        return hit, None
    if not variant_sku:
        raise RecordError(f"{hit.get('name')} has variants — pick the exact one",
                          status=409, extra={"variants": [
                              {"sku": v.get("sku"), "label": v.get("name")} for v in variants]})
    v = next((v for v in variants if v.get("sku") == variant_sku), None)
    if v is None:
        raise RecordError(f"{hit.get('name')} has no variant {variant_sku!r}", status=409,
                          extra={"variants": [{"sku": x.get("sku"), "label": x.get("name")} for x in variants]})
    return hit, v


async def set_links(db, redis, video: VideoRecord, links: list[dict], *, catalog: list[dict],
                    actor: str) -> list[VideoProductLink]:
    """The products the reel shows, replacing what was there. A link no longer
    named is retired (kept for the audit trail); a changed one gets a new
    revision. Changing what the reel shows withdraws its verification until
    staff approve again."""
    if not links:
        raise RecordError("name at least one product the reel shows")
    want = []
    for item in links:
        row, var = resolve_variant(catalog, str(item.get("product") or ""), item.get("variant_sku") or None)
        s, e = item.get("start_s"), item.get("end_s")
        for t in (s, e):
            if t is not None and (not isinstance(t, (int, float)) or t < 0):
                raise RecordError("timestamps are seconds from the start of the video")
        if s is not None and e is not None and e < s:
            raise RecordError("a product's moment must end after it starts")
        want.append({"hub_product_id": str(row.get("hub_product_id") or "") or None,
                     "product_slug": row.get("slug") or None, "product_name": row.get("name"),
                     "variant_id": str(var.get("variant_id")) if var and var.get("variant_id") is not None else None,
                     "variant_sku": (var or {}).get("sku") or row.get("sku") or None,
                     "variant_label": (var or {}).get("name") or None,
                     "includes": (str(item["includes"]).strip()[:1000] if item.get("includes") else None),
                     "start_s": s, "end_s": e})
    keys = [(w["variant_sku"], w["product_name"], w["start_s"]) for w in want]
    if len(set(keys)) != len(keys):
        raise RecordError("the same product at the same moment is listed twice")
    have = (await db.execute(select(VideoProductLink).where(
        VideoProductLink.video_id == video.id, VideoProductLink.status == "active"))).scalars().all()
    now = _now()
    out, matched = [], set()
    fields = ("hub_product_id", "product_slug", "product_name", "variant_id", "variant_sku",
              "variant_label", "includes", "start_s", "end_s")
    changed = False
    for w in want:
        cur = next((h for h in have if h.id not in matched and h.variant_sku == w["variant_sku"]
                    and h.product_name == w["product_name"]), None)
        if cur is None:
            link = VideoProductLink(video_id=video.id, status="active", revision=1, created_by=actor,
                                    created_at=now, updated_by=actor, updated_at=now, **w)
            db.add(link)
            await db.flush()
            await _audit(db, "link", link.id, 1, "linked", actor, None, pr.link_dict(link))
            changed = True
            out.append(link)
            continue
        matched.add(cur.id)
        before = pr.link_dict(cur)
        if any(getattr(cur, f) != w[f] for f in fields):
            for f in fields:
                setattr(cur, f, w[f])
            cur.revision = int(cur.revision or 1) + 1
            cur.updated_by, cur.updated_at = actor, now
            await _audit(db, "link", cur.id, cur.revision, "corrected", actor, before, pr.link_dict(cur))
            changed = True
        out.append(cur)
    for h in have:
        if h.id not in matched:
            before = pr.link_dict(h)
            h.status, h.revision, h.updated_by, h.updated_at = "retired", int(h.revision or 1) + 1, actor, now
            await _audit(db, "link", h.id, h.revision, "unlinked", actor, before, None)
            changed = True
    if changed and video.verified_at is not None:
        before = _video_state(video)
        video.verified_at, video.verified_by = None, None
        video.revision = int(video.revision or 0) + 1
        await _audit(db, "video", video.id, video.revision, "verification_withdrawn", actor, before,
                     _video_state(video))
    await _commit(db, redis)
    return out


async def approve(db, redis, video: VideoRecord, *, description: str, actor: str,
                  title: str | None = None, evidence: list[dict] | None = None) -> VideoRecord:
    """Staff approve (or correct) what the reel SHOWS. The record is verified
    only once this save has succeeded, and only with at least one link."""
    desc = " ".join(str(description or "").split())
    if len(desc) < 8:
        raise RecordError("describe what the video shows (a sentence at least)")
    if video.origin != pr.PUBLISHER:
        raise RecordError(f"{video.code} is not registered as one of our reels — register it first", status=409)
    if video.status != "active":
        raise RecordError(f"{video.code} is {video.status}", status=409)
    n = (await db.execute(select(VideoProductLink.id).where(
        VideoProductLink.video_id == video.id, VideoProductLink.status == "active"))).first()
    if n is None:
        raise RecordError("link the reel to at least one Hub product variant before approving", status=409)
    before = _video_state(video)
    video.approved_description = desc[:2000]
    if title is not None:
        video.title = title.strip()[:200] or None
    if evidence is not None:
        await db.execute(delete(VideoEvidence).where(VideoEvidence.video_id == video.id,
                                                     VideoEvidence.scope == pr.PUBLISHER,
                                                     VideoEvidence.source == "staff"))
        for e in evidence:
            kind = str(e.get("kind") or "")
            if kind not in EVIDENCE_KINDS or not str(e.get("text") or "").strip():
                raise RecordError(f"evidence needs a kind ({', '.join(EVIDENCE_KINDS)}) and text")
            db.add(VideoEvidence(video_id=video.id, kind=kind, t_start=e.get("t_start"), t_end=e.get("t_end"),
                                 text=str(e["text"]).strip()[:2000], scope=pr.PUBLISHER, source="staff",
                                 created_at=_now()))
    video.revision = int(video.revision or 0) + 1
    await _audit(db, "video", video.id, video.revision, "approved", actor, before, _video_state(video))
    await db.commit()                      # the save first …
    video.verified_at, video.verified_by = _now(), actor
    await db.commit()                      # … then the mark that it is verified
    await pr.bump(redis)
    return video


async def add_publication(db, redis, video: VideoRecord, body: dict, *, actor: str) -> VideoPublication:
    platform = str(body.get("platform") or "").strip().lower()
    if platform not in ("facebook", "instagram", "tiktok", "whatsapp", "youtube", "website"):
        raise RecordError("platform must be facebook, instagram, tiktok, whatsapp, youtube or website")
    post_id = str(body.get("post_id") or "").strip() or None
    url = str(body.get("url") or "").strip() or None
    if not post_id and not url:
        raise RecordError("a publication needs its post ID or its URL")
    cid = body.get("campaign_id")
    if cid:
        if await db.get(SalesCampaign, uuid.UUID(str(cid))) is None:
            raise RecordError("no such campaign", status=404)
    published = body.get("published_at")
    try:
        published = datetime.fromisoformat(str(published).replace("Z", "+00:00")) if published else None
        if published is not None and published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
    except ValueError:
        raise RecordError("published_at must be an ISO date or datetime")
    if post_id:
        dup = (await db.execute(select(VideoPublication).where(
            VideoPublication.platform == platform, VideoPublication.post_id == post_id))).scalar_one_or_none()
        if dup is not None and dup.video_id != video.id:
            raise RecordError("that post is already recorded for another video", status=409)
        if dup is not None:
            raise RecordError("that post is already recorded for this video", status=409)
    pub = VideoPublication(video_id=video.id, platform=platform, account=(body.get("account") or None),
                           post_id=post_id, url=url, url_key=pr.url_key(url) if url else None,
                           published_at=published, caption=(str(body.get("caption") or "").strip() or None),
                           campaign_id=uuid.UUID(str(cid)) if cid else None, status="active", revision=1,
                           created_by=actor, created_at=_now())
    db.add(pub)
    await db.flush()
    await _audit(db, "publication", pub.id, 1, "published", actor, None, pr.publication_dict(pub))
    await _commit(db, redis)
    await _forget_post_cache(redis, platform, post_id)
    return pub


async def _forget_post_cache(redis, platform: str, post_id: str | None) -> None:
    """The comment path's old redis identity for the post (runtime's
    postprod record) yields to the durable record."""
    if redis is None or not post_id:
        return
    try:
        await redis.delete(f"postprod:{platform}:{post_id}")
    except Exception:
        pass


async def set_publication_campaign(db, redis, pub: VideoPublication, campaign_id, *, actor: str) -> VideoPublication:
    before = pr.publication_dict(pub)
    if campaign_id and await db.get(SalesCampaign, uuid.UUID(str(campaign_id))) is None:
        raise RecordError("no such campaign", status=404)
    pub.campaign_id = uuid.UUID(str(campaign_id)) if campaign_id else None
    pub.revision = int(pub.revision or 1) + 1
    await _audit(db, "publication", pub.id, pub.revision, "campaign_set", actor, before, pr.publication_dict(pub))
    await _commit(db, redis)
    return pub


# ── retire and remove ────────────────────────────────────────────────────────

async def retire_video(db, redis, video: VideoRecord, *, actor: str, why: str = "") -> VideoRecord:
    """Out of Neema's answers, kept for tracing."""
    before = _video_state(video)
    video.status = "retired"
    video.revision = int(video.revision or 0) + 1
    await _audit(db, "video", video.id, video.revision, "retired", actor, before,
                 {**_video_state(video), "why": why[:300]})
    await _commit(db, redis)
    return video


async def retire_publication(db, redis, pub: VideoPublication, *, actor: str) -> VideoPublication:
    before = pr.publication_dict(pub)
    pub.status = "retired"
    pub.revision = int(pub.revision or 1) + 1
    await _audit(db, "publication", pub.id, pub.revision, "retired", actor, before, None)
    await _commit(db, redis)
    await _forget_post_cache(redis, pub.platform, pub.post_id)
    return pub


async def remove_media(db, redis, video: VideoRecord, *, actor: str, media_dir: str | None = None) -> dict:
    """Private media and everything derived from it leave the database: the
    stills (row and disk), the words heard, descriptions, fingerprints,
    evidence, sightings — and the derived words kept on the messages that
    carried this video. The row stays, emptied, so its code is never reused
    and the audit trail still points somewhere."""
    from sqlalchemy.orm.attributes import flag_modified
    from app.models.message import Message
    before = _video_state(video)
    copies = (await db.execute(select(VideoRecord).where(VideoRecord.same_as == video.id))).scalars().all()
    scrubbed_msgs = 0
    files = []
    for v in [video, *copies]:
        if v.sheet_name:
            files.append(v.sheet_name)
        v.sheet_jpeg = None
        v.sheet_name = None
        v.speech = None
        v.description = None
        v.approved_description = None
        v.fingerprint = None
        v.lang = None
        v.status = "removed"
        v.verified_at = None
        v.revision = int(v.revision or 0) + 1
        await db.execute(delete(VideoEvidence).where(VideoEvidence.video_id == v.id))
        await db.execute(delete(VideoSighting).where(VideoSighting.video_id == v.id))
        await db.execute(delete(VideoMatchCandidate).where(
            (VideoMatchCandidate.video_id == v.id) | (VideoMatchCandidate.candidate_id == v.id)))
        rows = (await db.execute(select(Message).where(
            Message.raw_meta["video"]["code"].astext == v.code))).scalars().all()
        for m in rows:
            meta = dict(m.raw_meta or {})
            vid = dict(meta.get("video") or {})
            for k in ("speech", "description", "sheet_url"):
                vid.pop(k, None)
            vid["removed"] = True
            meta["video"] = vid
            m.raw_meta = meta
            flag_modified(m, "raw_meta")
            scrubbed_msgs += 1
    await _audit(db, "video", video.id, video.revision, "media_removed", actor, before,
                 {"status": "removed", "copies": len(copies), "messages_scrubbed": scrubbed_msgs})
    await _commit(db, redis)
    removed_files = 0
    if media_dir:
        for name in files:
            try:
                os.remove(os.path.join(media_dir, name))
                removed_files += 1
            except OSError:
                pass
    return {"code": video.code, "copies": len(copies), "messages_scrubbed": scrubbed_msgs,
            "files_removed": removed_files}


# ── campaigns ────────────────────────────────────────────────────────────────

async def save_campaign(db, redis, body: dict, *, actor: str, campaign: SalesCampaign | None = None) -> SalesCampaign:
    from app.services import campaign_book as cb
    try:
        v = cb.validate(body)
    except ValueError as exc:
        raise RecordError(str(exc))
    now = _now()
    if campaign is None:
        campaign = SalesCampaign(code=(str(body.get("code") or "").strip().upper()[:40]
                                       or "CMP-" + secrets.token_hex(3).upper()),
                                 status="draft", revision=1, created_at=now, updated_at=now, **v)
        db.add(campaign)
        await db.flush()
        await _audit(db, "campaign", campaign.id, 1, "drafted", actor, None, cb.as_dict(campaign))
    else:
        if campaign.status == "ended":
            raise RecordError("an ended campaign is history; draft a new one", status=409)
        before = cb.as_dict(campaign)
        for k, val in v.items():
            setattr(campaign, k, val)
        campaign.revision = int(campaign.revision or 1) + 1
        campaign.updated_at = now
        if campaign.status == "approved":
            # a changed offer is a new offer: it must be approved again
            campaign.status, campaign.approved_by, campaign.approved_at = "draft", None, None
        await _audit(db, "campaign", campaign.id, campaign.revision, "edited", actor, before, cb.as_dict(campaign))
    await _commit(db, redis)
    return campaign


async def approve_campaign(db, redis, campaign: SalesCampaign, *, actor: str) -> SalesCampaign:
    from app.services import campaign_book as cb
    if campaign.status == "ended":
        raise RecordError("an ended campaign cannot be approved again", status=409)
    before = cb.as_dict(campaign)
    campaign.status, campaign.approved_by, campaign.approved_at = "approved", actor, _now()
    campaign.revision = int(campaign.revision or 1) + 1
    await _audit(db, "campaign", campaign.id, campaign.revision, "approved", actor, before, cb.as_dict(campaign))
    await _commit(db, redis)
    return campaign


async def end_campaign(db, redis, campaign: SalesCampaign, *, actor: str) -> SalesCampaign:
    """Ends now, everywhere: eligibility is read from this row on every turn."""
    from app.services import campaign_book as cb
    before = cb.as_dict(campaign)
    campaign.status, campaign.ended_at = "ended", _now()
    campaign.revision = int(campaign.revision or 1) + 1
    await _audit(db, "campaign", campaign.id, campaign.revision, "ended", actor, before, cb.as_dict(campaign))
    await _commit(db, redis)
    return campaign


# ── business terms ───────────────────────────────────────────────────────────

async def set_business_terms(db, redis, terms: dict, *, actor: str) -> dict:
    """Payment methods and delivery, by market: the approved settings every
    record's terms are read from. Withdrawing a method is `active: false`."""
    import json
    from app.services.app_settings import get_value, set_value
    pays = []
    for p in terms.get("payment_methods") or []:
        name = str((p or {}).get("name") or "").strip()
        if not name:
            raise RecordError("each payment method needs a name")
        pays.append({"name": name[:60], "active": bool(p.get("active", True)),
                     "markets": [str(m).upper() for m in (p.get("markets") or [])]})
    dl = []
    for d in terms.get("delivery") or []:
        t = str((d or {}).get("terms") or "").strip()
        if not t:
            raise RecordError("each delivery row needs its terms")
        dl.append({"terms": t[:400], "markets": [str(m).upper() for m in (d.get("markets") or [])]})
    before = pr.parse_business_terms(await get_value(db, pr.BUSINESS_TERMS_KEY))
    after = {"payment_methods": pays, "delivery": dl}
    await set_value(db, pr.BUSINESS_TERMS_KEY, json.dumps(after))
    await _audit(db, "terms", uuid.UUID(int=0), 0, "set", actor, before or None, after)
    await _commit(db, redis)
    return after


# ── quotes ───────────────────────────────────────────────────────────────────

async def record_quote(db, *, owner: str, product: str, amount, currency: str, sku: str | None = None,
                       label: str | None = None, quantity: int = 1, hub_product_id: str | None = None,
                       included: str | None = None, shipping_terms: str | None = None,
                       valid_until: datetime | None = None, campaign_id=None, video_code: str | None = None,
                       source: str = "neema", message_id: str | None = None,
                       conversation_id=None, actor: str | None = None,
                       issued_at: datetime | None = None) -> CustomerQuote:
    """Keep a price exactly as it was issued to this customer."""
    from decimal import Decimal
    cur = str(currency or "").upper()
    if len(cur) != 3:
        raise RecordError("a quote needs its currency")
    try:
        amt = Decimal(str(amount)).quantize(Decimal("0.01"))
    except Exception:
        raise RecordError("a quote needs its amount")
    q = CustomerQuote(owner=owner, conversation_id=conversation_id, product_name=str(product)[:300],
                      hub_product_id=hub_product_id, variant_sku=sku, variant_label=label,
                      quantity=int(quantity or 1), amount=amt, currency=cur, included=included,
                      shipping_terms=shipping_terms, valid_until=valid_until,
                      campaign_id=uuid.UUID(str(campaign_id)) if campaign_id else None,
                      video_code=video_code, source=source, message_id=message_id, status="confirmed",
                      issued_at=issued_at or _now(), created_by=actor)
    db.add(q)
    await db.flush()
    await _audit(db, "quote", q.id, 1, "issued", actor or source, None, pr.quote_dict(q))
    return q


async def record_sent_quote(owner: str, quote: list[dict], *, message_id: str | None = None) -> int:
    """The code-verified quote (services/quote_followup) Neema just sent, kept
    for good (PRODUCT_RECORDS; before that, the quote stays only on the
    message as it always has). Best-effort: never costs the customer their reply."""
    if not quote or not pr.enabled():
        return 0
    try:
        from app.database import AsyncSessionLocal
        async with AsyncSessionLocal() as db:
            n = 0
            for line in quote:
                if not isinstance(line, dict) or line.get("price") is None or not line.get("currency"):
                    continue
                await record_quote(db, owner=owner, product=line.get("name") or "",
                                   amount=line["price"], currency=line["currency"], sku=line.get("sku"),
                                   quantity=int(line.get("quantity") or 1),
                                   hub_product_id=str(line["product_id"]) if line.get("product_id") else None,
                                   source="neema", message_id=message_id)
                n += 1
            await db.commit()
            return n
    except Exception as exc:
        _log.info("quote not kept: %s", exc)
        return 0


async def withdraw_quote(db, redis, q: CustomerQuote, *, actor: str, why: str) -> CustomerQuote:
    before = pr.quote_dict(q)
    q.status = "withdrawn"
    await _audit(db, "quote", q.id, 2, "withdrawn", actor, before, {**pr.quote_dict(q), "why": why[:300]})
    await _commit(db, redis)
    return q


async def link_accepted_checkout(db, *, attempt_id, message_id, quote_ids, agent_id) -> None:
    """Record staff-attested quote acceptance for a checkout already placed in Hub."""
    from app.models.checkout_attempt import CheckoutAttempt
    from app.models.conversation import Conversation
    from app.models.message import Message, MsgDirection, MsgSender
    from app.services.checkout import PLACED, quote_for_cart
    from app.services.quote_followup import QUOTE_META

    invalid = "Checkout, customer acceptance, and quote must refer to the same confirmed terms"
    attempt = await db.scalar(select(CheckoutAttempt).where(CheckoutAttempt.id == attempt_id).with_for_update())
    if attempt is None or attempt.state != PLACED or not attempt.hub_order_id or attempt.person_id is None:
        raise RecordError(invalid, status=409)
    requested = set(quote_ids)
    existing = (await db.scalars(select(CheckoutQuoteLink).where(
        CheckoutQuoteLink.checkout_attempt_id == attempt.id,
    ))).all()
    if existing:
        if {link.quote_id for link in existing} == requested and all(
            link.acceptance_message_id == message_id for link in existing
        ):
            return
        raise RecordError("This checkout already has recorded quote evidence", status=409)

    reply = await db.get(Message, message_id)
    if (reply is None or reply.direction != MsgDirection.inbound or reply.sender != MsgSender.user
            or not reply.reply_to_id or not (reply.text or "").strip()):
        raise RecordError(invalid, status=409)
    sent = await db.get(Message, reply.reply_to_id)
    thread = await db.get(Conversation, reply.conversation_id) if reply.conversation_id else None
    if (sent is None or thread is None or sent.direction != MsgDirection.outbound
            or sent.conversation_id != thread.id or thread.person_id != attempt.person_id
            or sent.person_id != attempt.person_id or reply.person_id != attempt.person_id
            or not (sent.channel == reply.channel == thread.channel == attempt.channel)
            or (thread.wa_id if thread.channel == "whatsapp" else thread.external_id) != attempt.store_key
            or not sent.created_at <= reply.created_at <= attempt.created_at):
        raise RecordError(invalid, status=409)

    quotes = (await db.scalars(select(CustomerQuote)
        .where(CustomerQuote.id.in_(requested)).with_for_update(read=True))).all()
    source_ids = {str(sent.id), sent.waba_msg_id} - {None, ""}
    owner = f"{attempt.channel}:{attempt.store_key}"
    if not requested or len(quotes) != len(requested) or any(
        quote.owner != owner or quote.status != "confirmed" or quote.message_id not in source_ids
        or quote.conversation_id not in (None, thread.id)
        or (quote.valid_until and reply.created_at > quote.valid_until)
        for quote in quotes
    ):
        raise RecordError(invalid, status=409)

    # Read the terms recorded at checkout. This check has no effect on what
    # the customer is charged, the Hub order or any payment state.
    checkout = attempt.request or {}
    lines = checkout.get("accepted_lines") or []
    evidence = (sent.raw_meta or {}).get(QUOTE_META) or []
    try:
        selected = quote_for_cart(lines, evidence, attempt.accepted_currency) if checkout.get("quote_prices") else []
        found = Counter((str(line["product_id"]), line.get("sku") or None, line["quantity"],
                         line["currency"], Decimal(str(line["price"]))) for line in selected)
        recorded = Counter((quote.hub_product_id, quote.variant_sku or None, quote.quantity, quote.currency,
                            quote.amount) for quote in quotes)
        prices_match = all(Decimal(str(line["unit_price"])) == Decimal(str(quote["price"]))
                           for line, quote in zip(lines, selected, strict=True))
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        raise RecordError(invalid, status=409) from None
    if not selected or not prices_match or found != recorded:
        raise RecordError(invalid, status=409)
    db.add_all(CheckoutQuoteLink(
        checkout_attempt_id=attempt.id, quote_id=quote.id, acceptance_message_id=reply.id,
        linked_by_agent_id=agent_id, accepted_at=reply.created_at,
    ) for quote in quotes)
    await db.flush()


# ── look-alike candidates ────────────────────────────────────────────────────

async def review_candidate(db, redis, cand: VideoMatchCandidate, *, accept: bool, actor: str) -> VideoMatchCandidate:
    """Staff's word on a look-alike. Accepting makes that exact FILE a copy
    of the record (its hash then resolves to the verified products); it never
    carries the record's soundtrack."""
    if cand.status != "pending":
        raise RecordError(f"already {cand.status}", status=409)
    cand.status = "accepted" if accept else "rejected"
    cand.reviewed_by, cand.reviewed_at = actor, _now()
    if accept:
        copy = await db.get(VideoRecord, cand.video_id)
        root = await db.get(VideoRecord, cand.candidate_id)
        if copy is None or root is None:
            raise RecordError("the videos are gone", status=404)
        copy.same_as = root.id
        copy.file_meta = {**(copy.file_meta or {}), "accepted_copy_of": root.code, "accepted_by": actor}
        copy.revision = int(copy.revision or 0) + 1
    await _audit(db, "candidate", cand.id, 1, cand.status, actor, None,
                 {"video_id": str(cand.video_id), "candidate_id": str(cand.candidate_id), "method": cand.method})
    await _commit(db, redis)
    return cand


async def history(db, entity: str, entity_id) -> list[dict]:
    rows = (await db.execute(select(RecordRevision).where(
        RecordRevision.entity == entity, RecordRevision.entity_id == entity_id)
        .order_by(RecordRevision.at, RecordRevision.revision))).scalars().all()
    return [{"revision": r.revision, "action": r.action, "actor": r.actor, "at": pr._iso(r.at),
             "before": r.before, "after": r.after} for r in rows]
