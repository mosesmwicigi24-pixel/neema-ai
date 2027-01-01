"""Outbound sender for Meta channels + a channel dispatcher.

`send_meta_message` posts a reply to Messenger / Instagram via the Graph Send API
(`/me/messages` with the Page token). `send_to_channel` is the single outbound
seam every reply path calls: it routes to WhatsApp (the existing WABA sender) or
to Meta by the conversation's channel, using the conversation's `external_id` as
the recipient (== wa_id for WhatsApp, PSID/IGSID for Meta).
"""
import json
import logging
import re
import sys
from time import monotonic

import httpx

from app.core.config import settings

_log = logging.getLogger("neema.meta")

# Channels that send via the Meta Graph API (Page token) rather than WABA.
# "facebook" = Facebook Page comment conversations; it uses the same Send API
# and Page token as Messenger, so it routes identically here.
META_CHANNELS = ("messenger", "facebook", "instagram")


class MetaSendError(RuntimeError):
    """A definite refusal from Meta, carrying only a safe staff explanation."""

    def __init__(self, what: str, status: int, code=None, subcode=None, *, human_agent=False,
                 outside_window=False):
        self.code = code
        self.subcode = subcode
        self.human_agent_denied = human_agent
        reason = ("Cannot tag messages with HUMAN_AGENT without prior approval"
                  if human_agent else "outside of allowed window" if outside_window
                  else "provider refused the request")
        extra = f" (subcode {subcode})" if isinstance(subcode, int) else ""
        super().__init__(f"Meta {what} failed ({status}): (#{code or status}) {reason}{extra}")


class MetaCaptionFailure(RuntimeError):
    """The attachment was accepted; retrying the whole send would duplicate it."""

    def __init__(self, provider_id: str | None, *, caption_unknown: bool):
        self.provider_id = provider_id
        self.caption_unknown = caption_unknown
        super().__init__("Attachment accepted, but the caption is " +
                         ("unconfirmed" if caption_unknown else "not sent"))


# A verified provider refusal takes precedence over the deployment's configured
# allowance temporarily. This is a local evidence cache, not an approval change.
_HUMAN_AGENT_DENIED_UNTIL: dict[str, float] = {}


def human_agent_refused(page_id: str | None) -> bool:
    return _HUMAN_AGENT_DENIED_UNTIL.get(str(page_id or settings.meta_page_id or "default"), 0) > monotonic()


def _approval_cache_key(page_id: str | None) -> str:
    return f"meta:human-agent-refused:{page_id or settings.meta_page_id or 'default'}"


def _running_redis():
    # Use the shared connection already owned by the API lifespan. Importing
    # app.main here would instantiate a second application in isolated workers.
    app = getattr(sys.modules.get("app.main"), "app", None)
    return getattr(getattr(app, "state", None), "redis", None)


async def shared_human_agent_refused(page_id: str | None) -> bool:
    if human_agent_refused(page_id):
        return True
    redis = _running_redis()
    if redis is not None:
        try:
            return bool(await redis.get(_approval_cache_key(page_id)))
        except Exception:
            _log.info("Meta Human Agent denial cache unavailable")
    return False


async def _remember_human_agent_refusal(page_id: str | None) -> None:
    key = str(page_id or settings.meta_page_id or "default")
    _HUMAN_AGENT_DENIED_UNTIL[key] = monotonic() + 300
    redis = _running_redis()
    if redis is not None:
        try:
            await redis.set(_approval_cache_key(page_id), "1", ex=300)
        except Exception:
            _log.info("Meta Human Agent denial cache unavailable")


def _message_id(result: dict) -> str | None:
    value = result.get("message_id") if isinstance(result, dict) else None
    return str(value) if value else None


def token_for_page(page_id: str | None) -> str:
    """The Page token to act as: the page's own token when configured
    (META_PAGE_TOKENS="pageid:token,…"), else the global META_PAGE_TOKEN."""
    if page_id:
        tok = settings.page_token_map().get(str(page_id))
        if tok:
            return tok
    return settings.meta_page_token


async def _graph_post(path: str, body: dict, what: str, page_id: str | None = None) -> dict:
    """POST to the Graph API with the Page token in the Authorization header —
    NEVER in the URL, so the token can't leak into request logs or error
    messages. On failure, logs Facebook's message (token-free) and raises a clean
    error that carries no URL and no token."""
    token = token_for_page(page_id)
    if not token:
        raise RuntimeError(f"META_PAGE_TOKEN not configured — cannot {what}")
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{path}"
    from app.services.messaging import _UNKNOWN_AFTER_WRITE, SendOutcomeUnknown
    if body.get("tag") == "HUMAN_AGENT" and await shared_human_agent_refused(page_id):
        raise MetaSendError(what, 409, 100, 2018276, human_agent=True)
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json=body,
                timeout=httpx.Timeout(30.0, connect=10.0),
            )
    except _UNKNOWN_AFTER_WRITE as exc:
        # The request reached Meta and no answer came back: the message MAY be
        # delivered. The caller records it and never resends (audit, 2026-11-05).
        raise SendOutcomeUnknown(f"{type(exc).__name__}: {what} outcome unknown") from exc
    if not resp.is_success:
        try:
            error = resp.json().get("error") or {}
        except (ValueError, AttributeError):
            error = {}
        if not isinstance(error, dict):
            error = {}
        code, subcode = error.get("code"), error.get("error_subcode")
        code = code if isinstance(code, int) else None
        subcode = subcode if isinstance(subcode, int) else None
        # Only the unmistakable provider approval denial closes this lane.
        # Other code-100 invalid parameters may be unrelated to approval.
        denied = (body.get("tag") == "HUMAN_AGENT" and
                  (subcode == 2018276 or "approval" in str(error.get("message", "")).lower()))
        if denied:
            await _remember_human_agent_refusal(page_id)
        message = str(error.get("message", "")).lower()
        outside_window = subcode == 2018278 or "outside of allowed window" in message or "outside the allowed window" in message
        failure = MetaSendError(what, resp.status_code, code, subcode, human_agent=denied,
                                outside_window=outside_window)
        _log.error("%s", failure)
        raise failure
    try:
        return resp.json() if resp.content else {}
    except ValueError as exc:
        raise SendOutcomeUnknown(f"Meta {what} response could not be read; outcome unknown") from exc


async def send_meta_message(recipient_id: str, text: str, page_id: str | None = None,
                            human_agent: bool = False,
                            tag: str | None = None) -> str | None:
    """Send a text reply to a Messenger PSID / Instagram IGSID via the Send API,
    acting as the page that owns this PSID when page_id is given.

    `human_agent=True` sends under Meta's HUMAN_AGENT tag, which permits a reply
    up to SEVEN days after the customer's last message — the standard RESPONSE
    type is refused with error (#10) once the 24-hour window shuts. Only a real
    person may use it, so it is set by the human reply path and never by the AI.

    `tag` passes another Meta message tag through (Messenger only — Instagram
    supports no tag but HUMAN_AGENT). No caller sets one today: Meta sunset
    POST_PURCHASE_UPDATE, CONFIRMED_EVENT_UPDATE and ACCOUNT_UPDATE on
    2026-04-27 (error 100), so automation has no way past the 24 h window.
    `human_agent` wins when both are given."""
    body: dict = {
        "recipient": {"id": recipient_id},
        "message": {"text": text},
    }
    if human_agent:
        body["messaging_type"] = "MESSAGE_TAG"
        body["tag"] = "HUMAN_AGENT"
    elif tag:
        body["messaging_type"] = "MESSAGE_TAG"
        body["tag"] = tag
    else:
        body["messaging_type"] = "RESPONSE"
    return _message_id(await _graph_post("me/messages", body, "send message", page_id=page_id))


# Our media_type → Meta Send API attachment type.
_MEDIA_TYPE_TO_META = {"image": "image", "video": "video", "audio": "audio", "document": "file"}


async def send_meta_media(recipient_id: str, media_type: str, media_url: str,
                          caption: str | None = None, page_id: str | None = None,
                          human_agent: bool = False) -> str | None:
    """Send an image / video / audio / file to a Messenger PSID or Instagram IGSID
    via the Send API (attachment by URL). Meta attachments carry no caption, so a
    caption follows as a short text message — the same way Messenger shows an image
    with a caption. (Instagram DMs accept images; other types may be rejected by
    Meta and surface as a send error, which the caller handles.)

    `human_agent=True` claims Meta's HUMAN_AGENT tag, same as text: without it,
    a photo sent by a person in the 24h–7d window is refused with (#10) while
    their words go through — half a reply. Human-only, never set by the AI."""
    from app.core.media_urls import sign_for_meta
    meta_type = _MEDIA_TYPE_TO_META.get(media_type, "file")
    body: dict = {
        "recipient": {"id": recipient_id},
        "message": {"attachment": {"type": meta_type,
                                   "payload": {"url": sign_for_meta(media_url),
                                               "is_reusable": True}}},
    }
    if human_agent:
        body["messaging_type"] = "MESSAGE_TAG"
        body["tag"] = "HUMAN_AGENT"
    else:
        body["messaging_type"] = "RESPONSE"
    provider_id = _message_id(await _graph_post("me/messages", body, "send media", page_id=page_id))
    if caption:
        from app.services.messaging import SendOutcomeUnknown
        try:
            await send_meta_message(recipient_id, caption, page_id=page_id,
                                    human_agent=human_agent)
        except Exception as exc:
            raise MetaCaptionFailure(provider_id, caption_unknown=isinstance(exc, SendOutcomeUnknown)) from exc
    return provider_id


async def send_meta_carousel(recipient_id: str, elements: list[dict],
                             page_id: str | None = None) -> str | None:
    """Send a horizontal carousel of product cards (photo + title + subtitle + a
    'View' button) via the Send API generic template — the NATIVE Messenger /
    Instagram equivalent of the web-chat product cards. Up to 10 cards.

    Each element: {title, subtitle?, image_url?, default_action?, buttons?}.
    An image_url into our media store is signed for Meta here."""
    from app.core.media_urls import sign_for_meta
    elements = [({**el, "image_url": sign_for_meta(el["image_url"])}
                 if el.get("image_url") else el) for el in elements]
    result = await _graph_post("me/messages", {
        "recipient": {"id": recipient_id},
        "message": {"attachment": {"type": "template", "payload": {
            "template_type": "generic",
            "elements": elements[:10],
        }}},
    }, "send carousel", page_id=page_id)
    return result.get("message_id") if isinstance(result, dict) else None


# ── The public square is link-free (owner rule, absolute) ────────────────────
# Meta suppresses the reach of posts AND comments that carry an external link,
# so a PUBLIC comment reply never carries a URL: we answer, we invite them to
# message us, and the storefront link rides the private reply / DM instead.
#
# This is the LAST of three gates, and the only one that cannot be talked out
# of it: (1) the `public_comment` prompt addendum forbids links, (2) the reply
# templates in app/agent/runtime.py no longer contain one, and (3) this. A model
# slip, a new template, or a future caller cannot publish a link past here.
#
# Scheme-ful URLs, `www.` hosts, bare domains (bethanyhouse.co.ke/product/x) and
# e-mail addresses all count — a bare domain is a link to everyone reading it.
_TLDS = ("co\\.ke|or\\.ke|ac\\.ke|go\\.ke|com|net|org|io|app|shop|store|link"
         "|site|online|biz|info|africa")
_URL_RE = re.compile(
    r"(?i)(?:"
    r"(?:https?://|ftp://|www\.)\S+"                       # explicit URLs
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"                       # e-mail addresses
    rf"|\b(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:{_TLDS})\b(?:/\S*)?"
    r")"
)
# "Order here 👉 <link>" without its link is not a sentence. When a URL is cut
# out we also drop the pointer that aimed at it, then bin any line left with no
# word in it at all.
_POINTER_RE = re.compile(r"(?:👉|➡️|➡|=>|->)")
# Last resort: everything in the reply was a link. Better a warm, link-free line
# than an empty comment (which the Graph API rejects anyway).
LINK_FREE_FALLBACK = "Thank you 🙏 Send us a message and we'll help you order 💛"


# The country-hedge ban, enforced (owner rule): "…are you in Kenya? I can quote
# you in KES" kept appearing even after the prompt banned it — the model mirrors
# its OWN earlier replies in the thread history, so a bad habit outlives the
# prompt fix. Like links, it dies at the send boundary. Matches the question
# clause only, so "We're based in Nairobi, Kenya" is untouched.
_COUNTRY_ASK_RE = re.compile(
    r"(?i)[^.!?\n]*\b(?:are you (?:in|from|writing from) kenya"
    r"|(?:which|what) country are you"
    # the same hedge in Swahili — "Upo wapi?" went out under a thread
    r"|u(?:po|ko) wapi|uko nchi gani|unatoka (?:wapi|nchi gani)|je,? u(?:po|ko) kenya"
    r")\b[^.!?\n]*[.!?]?")


def sanitize_public_comment(text: str) -> tuple[str, list[str]]:
    """Strip every URL / e-mail — and every country-hedge question — out of a
    PUBLIC comment reply.

    Returns `(clean_text, removed)`. `removed` is empty when the text was
    already clean, which is the normal case — the templates and the prompt
    are supposed to keep it that way, and a non-empty `removed` means one of
    them regressed and should be fixed at the source."""
    raw = (text or "").strip()
    hedges = [h.strip() for h in _COUNTRY_ASK_RE.findall(raw)]
    if hedges:
        raw = re.sub(r"\s{2,}", " ", _COUNTRY_ASK_RE.sub("", raw)).strip(" \t-–—,;:")
    removed = _URL_RE.findall(raw) + hedges
    if not removed:
        return raw, []
    if not _URL_RE.search(raw):
        return (raw or LINK_FREE_FALLBACK), removed
    lines: list[str] = []
    for line in _URL_RE.sub("", raw).splitlines():
        line = _POINTER_RE.sub("", line)
        line = re.sub(r"\s{2,}", " ", line).strip(" \t-–—,;:")
        # A remnant with no letters or digits ("👉", "()") is noise, and so is a
        # decapitated CTA like "Order here" — two words that now lead nowhere.
        if re.search(r"[0-9A-Za-z]", line) and len(line.split()) > 2:
            lines.append(line)
    return ("\n".join(lines).strip() or LINK_FREE_FALLBACK), removed


async def reply_to_comment(comment_id: str, text: str, page_id: str | None = None,
                           channel: str = "facebook") -> str | None:
    """Public reply posted under a Facebook/Instagram comment.

    NO OUTBOUND LINKS EVER LEAVE HERE — see `sanitize_public_comment`. This is
    the send boundary for the public square, so the rule is enforced here rather
    than trusted to whoever composed the text. Private replies, Messenger/IG DMs
    and WhatsApp are untouched: links belong in all of those.

    The endpoint DIFFERS by platform: Facebook nests a reply as a comment-on-a-
    comment (`/{comment-id}/comments`), while Instagram has a dedicated replies
    edge (`/{ig-comment-id}/replies`). Posting the Facebook shape to an IG comment
    fails, which is why IG replies must route here."""
    safe, removed = sanitize_public_comment(text)
    if removed:
        _log.warning(
            "stripped %d link(s) from a public comment reply on %s (%s): %s — "
            "public comments must be link-free; fix the source that composed it",
            len(removed), comment_id, channel, removed)
    edge = "replies" if channel == "instagram" else "comments"
    posted = await _graph_post(f"{comment_id}/{edge}", {"message": safe},
                               "reply to comment", page_id=page_id)
    reply_id = (posted or {}).get("id")
    return str(reply_id) if reply_id else None


async def reply_to_comment_with_photo(comment_id: str, image_url: str, caption: str | None = None,
                                      page_id: str | None = None,
                                      channel: str = "facebook") -> str | None:
    """A PHOTO posted under a Facebook comment (owner, 2026-12-07: a colleague's
    photo in a comment thread failed with "upload-media → 500"). Facebook takes
    a picture on a comment reply as `attachment_url` on `/{comment-id}/comments`;
    the caption, if any, rides as its `message` and obeys the same no-links rule
    as every public reply. Instagram's comment replies take text only, so a
    photo there is refused with a reason the inbox can show."""
    if channel == "instagram":
        raise ValueError("Instagram comment replies can't carry a photo — "
                         "send it in a direct message instead.")
    from app.core.media_urls import sign_for_meta
    body: dict = {"attachment_url": sign_for_meta(image_url)}
    if caption:
        safe, removed = sanitize_public_comment(caption)
        if removed:
            _log.warning("stripped %d link(s) from a public photo caption on %s", len(removed), comment_id)
        if safe.strip():
            body["message"] = safe
    posted = await _graph_post(f"{comment_id}/comments", body, "photo reply to comment",
                               page_id=page_id)
    reply_id = (posted or {}).get("id")
    return str(reply_id) if reply_id else None


async def like_comment(comment_id: str, page_id: str | None = None,
                       channel: str = "facebook") -> bool:
    """The Page's Like on a comment (`POST /{comment-id}/likes`) — the reaction
    a shopkeeper gives a customer who spoke to them (owner, 2026-09-22: like
    every answered comment). THE HOUSE USES TWO REACTIONS ONLY, the Like and
    the Love (owner, 2026-09-22: "only likes and love — we do not use any
    other"); never Haha, Wow, Sad, Angry or Care. The Graph API lets a Page
    put only the Like on a comment (the `/likes` edge; there is no write edge
    for any other reaction), so the Like is the one reaction sent from here.
    Facebook only: the Instagram Graph API has no edge for a business account
    to like a comment. True when it landed; False on any failure — a Like is
    never worth a failed reply, so callers treat it as best-effort."""
    if not comment_id or channel == "instagram":
        return False
    try:
        # The Like edge, and nothing else: no reaction type is ever sent.
        await _graph_post(f"{comment_id}/likes", {}, "like comment", page_id=page_id)
        return True
    except Exception as exc:
        _log.info("comment %s not liked: %s", comment_id, exc)
        return False


async def send_private_reply(comment_id: str, text: str, page_id: str | None = None,
                             channel: str = "facebook") -> dict:
    """Private reply to a comment — opens a DM thread with the commenter. One-shot
    per comment and time-limited by Meta; after it the conversation continues as a
    normal DM (which the agent already handles).

    BOTH channels go through the Send API, addressing the COMMENT as the
    recipient (`recipient: {comment_id: …}`). The old Facebook-specific
    `/{comment_id}/private_replies` edge 400s on current Graph versions
    ("does not support this operation", subcode 33) — verified live 2026-08-10:
    every comment DM was failing, so the storefront link never reached anyone."""
    return await _graph_post("me/messages", {
        "recipient": {"comment_id": comment_id},
        "message": {"text": text},
    }, "send private reply", page_id=page_id)


async def fetch_profile(external_id: str, channel: str = "messenger", *, page_id: str | None = None) -> dict:
    """Best-effort: a Messenger/Instagram user's public profile (name + photo) via
    the User Profile API. The Page owns the scoped sender ID. Retain the
    existing field sets for Messenger and Instagram. Never log provider
    bodies, customer IDs or signed URLs. Returns {} on any error."""
    from app.services.customer_photos import meta_photo
    token = token_for_page(page_id)
    if not token or not external_id:
        return {}
    fields = "name,username,profile_pic" if channel == "instagram" else "first_name,last_name,profile_pic"
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{external_id}"
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                url,
                params={"fields": fields},
                headers={"Authorization": f"Bearer {token}"},
                timeout=15.0,
            )
        if resp.is_success:
            d = resp.json()
            if str(d.get("id")) != str(external_id):
                _log.info("Meta %s profile did not match the requested identity", channel)
                return {}
            name = (d.get("name") or d.get("username")
                    or f"{d.get('first_name', '')} {d.get('last_name', '')}".strip())
            out = {"name": name or None}
            for field in ("first_name", "last_name", "username"):
                value = d.get(field)
                if isinstance(value, str) and value.strip():
                    out[field] = value.strip()[:200]
            # An explicit null removes a photo. A missing field or failed read
            # is not evidence of deletion.
            pic = meta_photo(d.get("profile_pic"))
            if pic or ("profile_pic" in d and d["profile_pic"] is None):
                out["profile_pic"] = pic
            # Best-effort SECOND call for locale (e.g. "sw_KE") — a free country
            # hint. Separate request so an unapproved field can never break the
            # name fetch; any failure is silently ignored.
            try:
                async with httpx.AsyncClient() as client:
                    r2 = await client.get(
                        url, params={"fields": "locale"},
                        headers={"Authorization": f"Bearer {token}"},
                        timeout=10.0,
                    )
                locale_profile = r2.json() if r2.is_success else {}
                locale = locale_profile.get("locale")
                if str(locale_profile.get("id")) == str(external_id) and isinstance(locale, str) and locale.strip():
                    out["locale"] = locale.strip()[:20]
            except Exception:
                pass
            return out
        _log.info("Meta %s profile unavailable (HTTP %s)", channel, resp.status_code)
    except Exception as exc:
        _log.info("Meta %s profile unavailable (%s)", channel, type(exc).__name__)
    return {}


async def _video_post_context(post_id: str) -> dict:
    """Post-context shape for a Facebook VIDEO/REEL id. A reel's id is a video
    node: the post-shaped read (message/full_picture/attachments) 400s on it,
    so comments under reels arrived with NO caption and NO frame — the agent
    was identifying blind. The video node's own fields carry both: description
    (the caption) and picture (the poster frame the customer is looking at)."""
    if not settings.meta_page_token or not post_id:
        return {}
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{post_id}"
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                url,
                params={"fields": "description,title,picture,permalink_url"},
                headers={"Authorization": f"Bearer {settings.meta_page_token}"},
                timeout=15.0,
            )
        if not resp.is_success:
            return {}
        d = resp.json()
    except Exception:
        return {}
    title = (d.get("description") or d.get("title") or "").strip()
    thumb = d.get("picture") or ""
    if not title and not thumb:
        return {}
    permalink = d.get("permalink_url") or ""
    if permalink.startswith("/"):
        permalink = f"https://www.facebook.com{permalink}"
    return {"post_id": post_id, "title": (title or "Video post")[:200],
            "caption": title[:1500],
            "permalink": permalink, "thumb": thumb,
            "media_type": "video", "has_video": True}


async def live_video_ids(redis=None) -> set[str]:
    """The Page's videos that are broadcasting RIGHT NOW.

    A comment during a live stream is a different animal from a comment under a
    product photo: the viewer is greeting the room ("Watching from Liberia"),
    and the "post" shows a dozen products over an hour rather than one. Treating
    the two the same is how a broadcast about vestments answered every question
    with the price of a children's book.

    Graph will not serve live_status on the video node with a Page token (400),
    but the Page's own live_videos edge carries `status` — so ask the edge and
    keep the answer briefly. Cheap, cached 60s: a broadcast lasts an hour and
    comments arrive in bursts.

    Returns an empty set on any failure — unknown means "treat it as a normal
    post", which is the behaviour we had before. A FAILED lookup is never
    cached: only an answer Graph actually gave us is worth keeping for a minute.
    """
    if not settings.meta_page_token or not settings.meta_page_id:
        return set()

    key = "meta:live_video_ids"
    if redis is not None:
        try:
            cached = await redis.get(key)
            if cached is not None:
                return set(json.loads(cached))
        except Exception:
            pass

    ids: set[str] = set()
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"https://graph.facebook.com/{settings.meta_graph_version}/"
                f"{settings.meta_page_id}/live_videos",
                params={"fields": "id,status", "limit": "5"},
                headers={"Authorization": f"Bearer {settings.meta_page_token}"},
                timeout=10.0,
            )
        if not resp.is_success:
            # An expired page token answers 401, which is NOT "nothing is live".
            # Caching it as such would hold the wrong answer over the next
            # minute of a broadcast — exactly when the guard has to work. Fail
            # open, but do not remember failing open.
            _log.warning("live video lookup failed: HTTP %s — not caching",
                         resp.status_code)
            return set()
        for v in (resp.json().get("data") or []):
            if (v.get("status") or "").upper() == "LIVE" and v.get("id"):
                ids.add(str(v["id"]))
    except Exception as exc:
        _log.info("live video lookup failed: %s", exc)
        return set()

    if redis is not None:
        try:
            await redis.set(key, json.dumps(sorted(ids)), ex=60)
        except Exception:
            pass
    return ids


def post_is_live(post_id: str, live_ids: set[str]) -> bool:
    """True when this comment's post IS one of the running broadcasts.

    A feed comment on a live video carries `{page_id}_{video_id}` while the
    live_videos edge returns the bare video id — so the rule is exactly that
    shape, anchored: the whole id, or the id after the underscore. It used to
    ask whether the video id appeared ANYWHERE in the post id, which also says
    yes when the digits happen to fall inside a page id or a longer run.
    """
    pid = (post_id or "").strip()
    if not pid or not live_ids:
        return False
    return any(vid and (pid == vid or pid.endswith(f"_{vid}")) for vid in live_ids)


async def fetch_post_context(post_id: str, channel: str = "facebook") -> dict:
    """Best-effort: the source post a comment is replying to, so the inbox can
    show WHAT the customer is commenting on (they never say — "how much?" under a
    photo is meaningless without the photo).

    One Graph read on the post id with the Page token; returns a compact dict:
        {post_id, title, permalink, thumb, media_type, has_video}
    The FIELDS DIFFER by platform: a Facebook post has message/permalink_url/
    full_picture/attachments, an Instagram MEDIA object has caption/permalink/
    media_url/thumbnail_url/media_type. Meta rejects the whole call on unknown
    fields, so asking Facebook's shape of an IG media id returns nothing — which
    is why this is channel-aware. Returns {} on any error — the caller treats an
    empty context as "no card", never a failure. Callers should cache by post_id
    (posts don't change) to avoid re-fetching for every comment on the same post."""
    if not settings.meta_page_token or not post_id:
        return {}
    is_ig = channel == "instagram"
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{post_id}"
    fields = ("caption,permalink,media_url,media_type,thumbnail_url,timestamp" if is_ig else
              "message,permalink_url,full_picture,created_time,"
              "attachments{title,description,media_type,media{image{src}}}")
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                url,
                params={"fields": fields},
                headers={"Authorization": f"Bearer {settings.meta_page_token}"},
                timeout=15.0,
            )
        if not resp.is_success:
            _log.info("post context fetch for %s → %s", post_id, resp.status_code)
            # A reel/video id rejects the post-shaped fields wholesale — read
            # it as the video node it is (caption + poster frame).
            return {} if is_ig else await _video_post_context(post_id)
        d = resp.json()
    except Exception as exc:
        _log.info("post context fetch for %s failed: %s", post_id, exc)
        return {}

    if is_ig:
        # IG media_type: IMAGE | VIDEO | CAROUSEL_ALBUM. A VIDEO's media_url IS
        # the mp4; thumbnail_url is its poster (images have no thumbnail_url).
        mt = (d.get("media_type") or "").lower()
        is_video = "video" in mt
        title = (d.get("caption") or "").strip() or (
            {"video": "Video post", "image": "Photo post",
             "carousel_album": "Photo album"}.get(mt, "a post"))
        thumb = d.get("thumbnail_url") or (None if is_video else d.get("media_url"))
        return {
            "post_id":    post_id,
            "title":      title[:200],
            # The caption WHOLE (2026-09-26): a giveaway's rule can sit past
            # the 200-char title the inbox card shows.
            "caption":    (d.get("caption") or "").strip()[:1500],
            "permalink":  d.get("permalink") or "",
            "thumb":      thumb or "",
            "media_type": "video" if is_video else ("photo" if mt else ""),
            "has_video":  is_video,
        }

    att = ((d.get("attachments") or {}).get("data") or [{}])[0]
    title = (d.get("message") or att.get("title") or att.get("description") or "").strip()
    mt = (att.get("media_type") or "").lower()
    if not title:
        _MEDIA_LABEL = {"photo": "Photo post", "video": "Video post",
                        "share": "Shared link", "album": "Photo album"}
        title = _MEDIA_LABEL.get(mt, "a post")
    thumb = (d.get("full_picture")
             or (((att.get("media") or {}).get("image") or {}).get("src")))
    is_video = "video" in mt or "reel" in mt
    return {
        "post_id":    post_id,
        "title":      title[:200],
        # The caption WHOLE (2026-09-26): a giveaway's rule can sit past the
        # 200-char title the inbox card shows.
        "caption":    (d.get("message") or att.get("title") or att.get("description") or "").strip()[:1500],
        "permalink":  d.get("permalink_url") or "",
        "thumb":      thumb or "",
        # So the inbox can offer inline playback for a reel/video vs a photo.
        # The direct source URL expires, so it's fetched fresh on play (see
        # fetch_post_video_url), never cached with this stable context.
        "media_type": "video" if is_video else ("photo" if mt in ("photo", "album") else ""),
        "has_video":  is_video,
    }


async def fetch_post_video_url(post_id: str, channel: str = "facebook") -> str | None:
    """Fresh direct video source (MP4) for one of OUR page's video posts/reels,
    so the inbox can play it inline — the agent never leaves to Facebook. The URL
    is a short-lived signed CDN link, so callers cache it only briefly and
    re-fetch on demand. On Instagram the media object's `media_url` IS the mp4
    (there is no attachments edge). None when the post has no video or on error."""
    if not settings.meta_page_token or not post_id:
        return None
    base = f"https://graph.facebook.com/{settings.meta_graph_version}"
    hdr = {"Authorization": f"Bearer {settings.meta_page_token}"}
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            if channel == "instagram":
                r = await client.get(f"{base}/{post_id}",
                                     params={"fields": "media_type,media_url"}, headers=hdr)
                if not r.is_success:
                    return None
                d = r.json()
                if "video" in (d.get("media_type") or "").lower():
                    return d.get("media_url")
                return None
            resp = await client.get(
                f"{base}/{post_id}",
                params={"fields": "attachments{media_type,media{source},target{id}}"},
                headers=hdr,
            )
            if not resp.is_success:
                return None
            att = ((resp.json().get("attachments") or {}).get("data") or [{}])[0]
            src = ((att.get("media") or {}).get("source"))
            if src:
                return src
            vid = (att.get("target") or {}).get("id")   # fall back: the video object's source
            if vid:
                r2 = await client.get(f"{base}/{vid}", params={"fields": "source"}, headers=hdr)
                if r2.is_success:
                    return r2.json().get("source")
    except Exception as exc:
        _log.info("post video fetch for %s failed: %s", post_id, exc)
    return None


async def page_of_contact(channel: str, external_id: str) -> str | None:
    """Best-effort: the Meta page that owns this contact (stamped on the identity
    at capture — PSIDs are page-scoped). None → the global-token fallback. Skips
    the DB round-trip entirely on single-token setups."""
    if not settings.page_token_map():
        return str(settings.meta_page_id) if settings.meta_page_id else None
    try:
        from sqlalchemy import select
        from app.database import AsyncSessionLocal
        from app.models.person import Identity
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(
                select(Identity.raw_profile).where(
                    Identity.external_id == external_id,
                    Identity.channel == channel)
            )).scalars().all()
        for rp in rows:
            pid = (rp or {}).get("page_id")
            if pid:
                return str(pid)
    except Exception:
        pass
    return None


async def send_typing_on(recipient: str, page_id: str | None = None) -> None:
    """Show Messenger/IG "typing…" bubbles while Neema composes — the presence
    a human at the page's inbox has. Clears when the reply sends. Best-effort:
    never delays or breaks the actual reply."""
    token = token_for_page(page_id)
    if not (token and recipient):
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                f"https://graph.facebook.com/{settings.meta_graph_version}/me/messages",
                params={"access_token": token},
                json={"recipient": {"id": recipient}, "sender_action": "typing_on"},
            )
    except Exception:
        pass


async def send_to_channel(channel: str, recipient: str, text: str,
                          page_id: str | None = None,
                          context_wamid: str | None = None,
                          human_agent: bool = False,
                          tag: str | None = None) -> str | None:
    """Dispatch an outbound text reply to the right transport for `channel`.
    `recipient` is the conversation's external_id (wa_id | PSID | IGSID).
    `context_wamid` (WhatsApp only) makes the message a native reply-quote of the
    customer's message — Meta's DM Send API has no equivalent, so it's ignored there.
    Returns the provider message ID on WhatsApp and Meta DM channels so the
    caller can persist its acceptance evidence."""
    if channel != "whatsapp":
        # Messenger, Instagram and TikTok show markdown raw ("**$450 USD**"
        # went out under a comment, asterisks and all) — strip the marks at
        # the seam, keep the words. WhatsApp keeps its single *bold*.
        from app.agent.voice import strip_markdown
        text = strip_markdown(text)
    if channel == "tiktok":
        # Two eras, one seam. Native (Business Messaging API authorized):
        # send like any other channel — this is what lets the async agent path,
        # dashboard humans and the hold line reach TikTok. Pre-native (ManyChat
        # relay only): refuse loudly — the reply travels ONLY in the ManyChat
        # webhook response, and nothing here may WABA-send to a subscriber id.
        from app.services import tiktok_native
        if tiktok_native.configured():
            return await tiktok_native.send_to_user(recipient, text)
        raise RuntimeError(
            "TikTok has no outbound send API — reply from ManyChat Live Chat "
            "(or let Neema answer in the webhook response).")
    if channel in META_CHANNELS:
        if page_id is None:
            page_id = await page_of_contact(channel, recipient)
        return await send_meta_message(recipient, text, page_id=page_id,
                                       human_agent=human_agent,
                                       tag=(tag if channel == "messenger" else None))
    # WhatsApp — the existing WABA sender expects a bare number (no '+').
    from app.services.messaging import _send_waba
    return await _send_waba((recipient or "").lstrip("+"), text, context_wamid=context_wamid)


async def fetch_conversation_names(page_id: str | None = None, max_pages: int = 50) -> dict:
    """PSID → display name for everyone who has EVER messaged the page, from the
    page-level Conversations API (`/me/conversations?fields=participants`).

    This works where the per-user Profile API 400s: Meta only serves individual
    profile lookups for recently-active users, but the conversation participant
    list carries names for the whole history. One paged sweep names the entire
    backlog. Best-effort — returns {} on any failure."""
    token = token_for_page(page_id)
    if not token:
        return {}
    names: dict[str, str] = {}
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/me/conversations"
    params = {"fields": "participants", "limit": "100"}
    try:
        async with httpx.AsyncClient() as client:
            for _ in range(max_pages):
                resp = await client.get(url, params=params,
                                        headers={"Authorization": f"Bearer {token}"},
                                        timeout=30.0)
                if not resp.is_success:
                    _log.info("conversation-names sweep → %s: %s",
                              resp.status_code, resp.text[:200])
                    break
                d = resp.json()
                for conv in d.get("data", []):
                    for part in ((conv.get("participants") or {}).get("data") or []):
                        pid, name = str(part.get("id") or ""), (part.get("name") or "").strip()
                        # Skip the page itself (it participates in every thread).
                        if pid and name and pid not in settings.page_token_map() \
                                and pid != str(page_id or ""):
                            names.setdefault(pid, name)
                nxt = ((d.get("paging") or {}).get("next"))
                if not nxt:
                    break
                url, params = nxt, None          # `next` is a full URL
    except Exception as exc:
        _log.info("conversation-names sweep failed: %s", exc)
    return names
