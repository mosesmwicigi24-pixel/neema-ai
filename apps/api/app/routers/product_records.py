"""Staff endpoints for durable product and campaign records (owner, 2026-12-14).

    POST /admin/records/videos                 register a reel (upload, SHA-256 or VID)
    GET  /admin/records/videos/{code}          the record, its links, publications, history
    PUT  /admin/records/videos/{code}/products link it to exact Hub variants
    POST /admin/records/videos/{code}/approve  approve what it shows → verified
    POST /admin/records/videos/{code}/publications   where it was published
    POST /admin/records/videos/{code}/retire   out of Neema's answers
    POST /admin/records/videos/{code}/remove   private media and what came from it, gone
    GET  /admin/records/variants?q=            Hub products + variants, to pick from and prefill
    GET  /admin/records/lookup?url=|post=|vid= what Neema would answer from (no model)
    campaigns, business terms, quotes and look-alike candidates below.

Nothing here calls a model. Approving and correcting need `manage_catalog`;
campaigns, business terms and removal need `manage_settings`.
"""
from __future__ import annotations

import os
import tempfile
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import permissions_of, requires
from app.database import get_db
from app.models.agent import Agent
from app.models.product_record import (CustomerQuote, SalesCampaign, VideoMatchCandidate, VideoProductLink,
                                       VideoPublication)
from app.models.video_record import VideoRecord
from app.services import campaign_book as cb, product_records as pr, record_registry as reg

router = APIRouter()

MAX_UPLOAD = 200_000_000


def _who(agent) -> str:
    return (getattr(agent, "name", "") or getattr(agent, "email", "") or "staff").strip()[:120]


def _fail(exc: reg.RecordError):
    detail = {"message": str(exc), **exc.extra} if exc.extra else str(exc)
    raise HTTPException(status_code=exc.status, detail=detail)


async def _catalog(db, request):
    from app.services import messaging as svc
    return await svc.catalog_items(db, request.app.state.redis)


async def _video(db, code: str) -> VideoRecord:
    try:
        return await reg.video_by_code(db, code)
    except reg.RecordError as exc:
        _fail(exc)


async def _full(db, v: VideoRecord) -> dict:
    links = (await db.execute(select(VideoProductLink).where(VideoProductLink.video_id == v.id)
                              .order_by(VideoProductLink.created_at))).scalars().all()
    pubs = (await db.execute(select(VideoPublication).where(VideoPublication.video_id == v.id)
                             .order_by(VideoPublication.created_at))).scalars().all()
    return {**reg._video_state(v), "sha256": v.sha256, "seconds": v.duration_s,
            "has_audio": v.has_audio, "file_meta": v.file_meta,
            "products": [{**pr.link_dict(x), "status": x.status} for x in links],
            "publications": [{**pr.publication_dict(p), "status": p.status} for p in pubs],
            "verified": pr.usable(v),
            "history": await reg.history(db, "video", v.id)}


# ── videos ───────────────────────────────────────────────────────────────────

@router.post("/records/videos")
async def register_video(request: Request, file: UploadFile | None = File(None),
                         sha256: str | None = Form(None), code: str | None = Form(None),
                         title: str | None = Form(None), db: AsyncSession = Depends(get_db),
                         agent: Agent = Depends(requires("manage_catalog"))):
    """One of our reels: the file itself (its hash becomes its permanent VID),
    or the SHA-256 / VID of a video already in the library."""
    path = None
    try:
        if file is not None:
            fd, path = tempfile.mkstemp(prefix="neema-reel-", suffix=".video")
            size = 0
            with os.fdopen(fd, "wb") as out:
                while chunk := await file.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise HTTPException(status_code=413, detail="the file is too large")
                    out.write(chunk)
        elif code:
            sha256 = (await _video(db, code)).sha256
        row = await reg.register_file(db, request.app.state.redis, path=path, sha256=sha256,
                                      title=title, actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    finally:
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
    return await _full(db, row)


@router.get("/records/videos/{code}")
async def get_video(code: str, db: AsyncSession = Depends(get_db),
                    agent: Agent = Depends(requires("view_catalog"))):
    return await _full(db, await _video(db, code))


@router.put("/records/videos/{code}/products")
async def link_products(code: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(requires("manage_catalog"))):
    """{"products": [{"product": "<hub id|slug|name>", "variant_sku": "…",
    "includes": "…", "start_s": 3, "end_s": 9}]} — the exact variants."""
    v = await _video(db, code)
    try:
        await reg.set_links(db, request.app.state.redis, v, list(body.get("products") or []),
                            catalog=await _catalog(db, request), actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return await _full(db, v)


@router.post("/records/videos/{code}/approve")
async def approve_video(code: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(requires("manage_catalog"))):
    """{"description": "what the video shows", "title": …, "evidence": [{"kind":
    "onscreen_text", "t_start": 4, "text": "…"}]}"""
    v = await _video(db, code)
    try:
        await reg.approve(db, request.app.state.redis, v, description=str(body.get("description") or ""),
                          title=body.get("title"), evidence=body.get("evidence"), actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return await _full(db, v)


@router.post("/records/videos/{code}/publications")
async def add_publication(code: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                          agent: Agent = Depends(requires("manage_catalog"))):
    v = await _video(db, code)
    try:
        await reg.add_publication(db, request.app.state.redis, v, body, actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return await _full(db, v)


@router.put("/records/publications/{pub_id}/campaign")
async def publication_campaign(pub_id: uuid.UUID, request: Request, body: dict,
                               db: AsyncSession = Depends(get_db),
                               agent: Agent = Depends(requires("manage_settings"))):
    pub = await db.get(VideoPublication, pub_id)
    if pub is None:
        raise HTTPException(status_code=404, detail="no such publication")
    try:
        await reg.set_publication_campaign(db, request.app.state.redis, pub, body.get("campaign_id"),
                                           actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return pr.publication_dict(pub)


@router.post("/records/publications/{pub_id}/retire")
async def retire_publication(pub_id: uuid.UUID, request: Request, db: AsyncSession = Depends(get_db),
                             agent: Agent = Depends(requires("manage_catalog"))):
    pub = await db.get(VideoPublication, pub_id)
    if pub is None:
        raise HTTPException(status_code=404, detail="no such publication")
    await reg.retire_publication(db, request.app.state.redis, pub, actor=_who(agent))
    return {"ok": True}


@router.post("/records/videos/{code}/retire")
async def retire_video(code: str, request: Request, body: dict | None = None,
                       db: AsyncSession = Depends(get_db),
                       agent: Agent = Depends(requires("manage_catalog"))):
    v = await _video(db, code)
    await reg.retire_video(db, request.app.state.redis, v, actor=_who(agent),
                           why=str((body or {}).get("why") or ""))
    return await _full(db, v)


@router.post("/records/videos/{code}/remove")
async def remove_video(code: str, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                       agent: Agent = Depends(requires("manage_settings"))):
    """Irreversible: {"confirm": "<code>"} must repeat the video's code."""
    v = await _video(db, code)
    if str(body.get("confirm") or "").upper() != v.code:
        raise HTTPException(status_code=422, detail=f'confirm with {{"confirm": "{v.code}"}} — this cannot be undone')
    from app.routers.media import MEDIA_DIR
    return await reg.remove_media(db, request.app.state.redis, v, actor=_who(agent), media_dir=MEDIA_DIR)


# ── picking a variant, and seeing what Neema would answer ────────────────────

@router.get("/records/variants")
async def variants(request: Request, q: str = "", db: AsyncSession = Depends(get_db),
                   agent: Agent = Depends(requires("view_catalog"))):
    """Hub products matching `q`, each with its exact variants and the stable
    facts staff may prefill ("comes with") from the Hub."""
    from app.agent.tools import _product_candidates
    catalog = await _catalog(db, request)
    rows = _product_candidates(q, catalog)[:12] if q.strip() else []
    return {"products": [{
        "hub_product_id": p.get("hub_product_id"), "slug": p.get("slug"), "name": p.get("name"),
        "sku": p.get("sku"), "category": p.get("category"), "description": p.get("description"),
        "image": p.get("thumbnail_url"),
        "variants": [{"sku": v.get("sku"), "label": v.get("name"), "attributes": v.get("attributes"),
                      "in_stock": v.get("in_stock")} for v in (p.get("variants") or [])],
    } for p in rows]}


@router.get("/records/lookup")
async def lookup(request: Request, url: str | None = None, post: str | None = None,
                 platform: str = "facebook", vid: str | None = None, sha256: str | None = None,
                 owner: str | None = None, question: str | None = None,
                 db: AsyncSession = Depends(get_db), agent: Agent = Depends(requires("view_catalog"))):
    """The record and the block a turn would read — the same code path the
    customer channels use, without a model."""
    rec = await pr.lookup(request.app.state.redis, url=url, post=(platform, post) if post else None,
                          code=vid, sha256=sha256, db=db)
    if rec is None:
        return {"record": None}
    block = await pr.context(request.app.state.redis, rec, owner=owner or f"{platform}:_staff_",
                             channel=platform, question=question, db=db)
    return {"record": rec, "note": block, "customer_facing": pr.enabled()}


@router.get("/posts/{post_id}/record")
async def post_record(post_id: str, request: Request, channel: str = "facebook",
                      db: AsyncSession = Depends(get_db), agent: Agent = Depends(requires("view_catalog"))):
    """The inbox post card: is this post one of our registered reels?"""
    pub = (await db.execute(select(VideoPublication).where(
        VideoPublication.platform == channel, VideoPublication.post_id == post_id))).scalars().first()
    if pub is None:
        return {"post_id": post_id, "record": None}
    v = await db.get(VideoRecord, pub.video_id)
    return {"post_id": post_id, "record": await _full(db, v) if v else None}


# ── campaigns ────────────────────────────────────────────────────────────────

@router.get("/records/campaigns")
async def campaigns(db: AsyncSession = Depends(get_db), include_ended: bool = True,
                    agent: Agent = Depends(requires("view_catalog"))):
    """Every campaign, ended ones included: an old enquiry is traced by them."""
    return {"campaigns": await cb.load(db, include_ended=include_ended)}


@router.post("/records/campaigns")
async def create_campaign(request: Request, body: dict, db: AsyncSession = Depends(get_db),
                          agent: Agent = Depends(requires("manage_settings"))):
    try:
        c = await reg.save_campaign(db, request.app.state.redis, body, actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return cb.as_dict(c)


async def _campaign(db, cid: uuid.UUID) -> SalesCampaign:
    c = await db.get(SalesCampaign, cid)
    if c is None:
        raise HTTPException(status_code=404, detail="no such campaign")
    return c


@router.put("/records/campaigns/{cid}")
async def edit_campaign(cid: uuid.UUID, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(requires("manage_settings"))):
    try:
        c = await reg.save_campaign(db, request.app.state.redis, body, actor=_who(agent),
                                    campaign=await _campaign(db, cid))
    except reg.RecordError as exc:
        _fail(exc)
    return cb.as_dict(c)


@router.post("/records/campaigns/{cid}/approve")
async def approve_campaign(cid: uuid.UUID, request: Request, db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(requires("manage_settings"))):
    try:
        c = await reg.approve_campaign(db, request.app.state.redis, await _campaign(db, cid), actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return cb.as_dict(c)


@router.post("/records/campaigns/{cid}/end")
async def end_campaign(cid: uuid.UUID, request: Request, db: AsyncSession = Depends(get_db),
                       agent: Agent = Depends(requires("manage_settings"))):
    c = await reg.end_campaign(db, request.app.state.redis, await _campaign(db, cid), actor=_who(agent))
    return cb.as_dict(c)


@router.get("/records/campaigns/{cid}/history")
async def campaign_history(cid: uuid.UUID, db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(requires("view_catalog"))):
    return {"history": await reg.history(db, "campaign", cid)}


# ── business terms ───────────────────────────────────────────────────────────

@router.get("/records/business-terms")
async def get_terms(db: AsyncSession = Depends(get_db), agent: Agent = Depends(requires("view_catalog"))):
    from app.services.app_settings import get_value
    return pr.parse_business_terms(await get_value(db, pr.BUSINESS_TERMS_KEY))


@router.put("/records/business-terms")
async def put_terms(request: Request, body: dict, db: AsyncSession = Depends(get_db),
                    agent: Agent = Depends(requires("manage_settings"))):
    try:
        return await reg.set_business_terms(db, request.app.state.redis, body, actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)


# ── quotes ───────────────────────────────────────────────────────────────────

@router.get("/records/quotes")
async def quotes(owner: str, db: AsyncSession = Depends(get_db),
                 agent: Agent = Depends(requires("view_orders"))):
    rows = (await db.execute(select(CustomerQuote).where(CustomerQuote.owner == owner)
                             .order_by(CustomerQuote.issued_at.desc()).limit(50))).scalars().all()
    return {"quotes": [{**pr.quote_dict(q), "status": q.status} for q in rows]}


@router.post("/records/quotes")
async def confirm_quote(request: Request, body: dict, db: AsyncSession = Depends(get_db),
                        agent: Agent = Depends(requires("manage_orders"))):
    """A quote a colleague confirmed to a customer, exactly as issued."""
    from datetime import datetime
    vu = body.get("valid_until")
    owner, product = str(body.get("owner") or ""), str(body.get("product") or "")
    if ":" not in owner or not product:
        raise HTTPException(status_code=422, detail='a quote needs its customer ("<channel>:<id>") and its product')
    try:
        q = await reg.record_quote(
            db, owner=owner, product=product,
            amount=body.get("amount"), currency=str(body.get("currency") or ""), sku=body.get("sku"),
            label=body.get("variant_label"), quantity=int(body.get("quantity") or 1),
            included=body.get("included"), shipping_terms=body.get("shipping_terms"),
            valid_until=datetime.fromisoformat(vu) if vu else None, campaign_id=body.get("campaign_id"),
            video_code=body.get("video_code"), source="staff", actor=_who(agent))
        await db.commit()
    except reg.RecordError as exc:
        await db.rollback()
        _fail(exc)
    except ValueError as exc:
        await db.rollback()
        raise HTTPException(status_code=422, detail=str(exc))
    return pr.quote_dict(q)


class AcceptedQuoteLinkRequest(BaseModel):
    checkout_attempt_id: uuid.UUID
    acceptance_message_id: uuid.UUID
    quote_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)


@router.post("/records/quotes/checkout-links")
async def record_accepted_quote_link(
    body: AcceptedQuoteLinkRequest, db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(requires("manage_orders")),
):
    """A staff member attests that this specific reply accepts the quoted checkout."""
    if not {"view_conversations", "view_orders"} <= await permissions_of(db, agent):
        raise HTTPException(status_code=403, detail="Inbox and order access required")
    try:
        await reg.link_accepted_checkout(db, attempt_id=body.checkout_attempt_id,
            message_id=body.acceptance_message_id, quote_ids=body.quote_ids, agent_id=agent.id)
        await db.commit()
    except reg.RecordError as exc:
        await db.rollback()
        _fail(exc)
    return {"ok": True}


@router.post("/records/quotes/{qid}/withdraw")
async def withdraw_quote(qid: uuid.UUID, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                         agent: Agent = Depends(requires("manage_orders"))):
    q = await db.get(CustomerQuote, qid)
    if q is None:
        raise HTTPException(status_code=404, detail="no such quote")
    await reg.withdraw_quote(db, request.app.state.redis, q, actor=_who(agent), why=str(body.get("why") or ""))
    return {**pr.quote_dict(q), "status": q.status}


# ── look-alike candidates ────────────────────────────────────────────────────

@router.get("/records/candidates")
async def candidates(db: AsyncSession = Depends(get_db), agent: Agent = Depends(requires("view_catalog"))):
    rows = (await db.execute(select(VideoMatchCandidate).where(VideoMatchCandidate.status == "pending")
                             .order_by(VideoMatchCandidate.created_at.desc()).limit(100))).scalars().all()
    out = []
    for c in rows:
        a, b = await db.get(VideoRecord, c.video_id), await db.get(VideoRecord, c.candidate_id)
        out.append({"id": str(c.id), "method": c.method, "detail": c.detail,
                    "video": a.code if a else None, "looks_like": b.code if b else None,
                    "looks_like_verified": pr.usable(b), "created_at": pr._iso(c.created_at)})
    return {"candidates": out}


@router.post("/records/candidates/{cid}")
async def review_candidate(cid: uuid.UUID, request: Request, body: dict, db: AsyncSession = Depends(get_db),
                           agent: Agent = Depends(requires("manage_catalog"))):
    c = await db.get(VideoMatchCandidate, cid)
    if c is None:
        raise HTTPException(status_code=404, detail="no such candidate")
    try:
        await reg.review_candidate(db, request.app.state.redis, c, accept=bool(body.get("accept")),
                                   actor=_who(agent))
    except reg.RecordError as exc:
        _fail(exc)
    return {"id": str(c.id), "status": c.status}


@router.get("/records/paid-reads")
async def paid_reads_view(db: AsyncSession = Depends(get_db), agent: Agent = Depends(requires("view_analytics"))):
    from app.services import paid_reads
    return await paid_reads.budget_view(db)
