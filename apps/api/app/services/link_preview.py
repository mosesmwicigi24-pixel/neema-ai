"""Open the links customers share.

A customer who pastes `facebook.com/share/p/1Bp5DJdS3j/` is pointing at a
product — usually one of OUR posts — and asking about it without words. Neema
used to answer "I'm not able to open that link, could you tell me in words what
caught your eye?", which is honest and useless: the answer was one hop away and
the customer had already done the pointing.

Resolution is two steps, because a share slug carries nothing on its own:

  1. Fetch it as `facebookexternalhit/1.1`. That UA matters — Facebook serves a
     bot-check 400 to a browser UA on these slugs, but redirects the crawler
     straight to the canonical `story.php?story_fbid=<post>&id=<page>`.
  2. Compose the Graph post id as `<page>_<post>` and read it with the Page
     token, which gives the real caption and the post photo.

When the id can't be composed (a `pfbid…` permalink, someone else's page), we
fall back to the Open Graph tags already in the crawler's HTML — less detail,
but still enough to know what they are looking at.

Everything is best-effort and cached: a post's content doesn't change, and a
link Neema can't open must never cost the customer their reply.
"""
from __future__ import annotations

import html as _html
import json
import logging
import re
from urllib.parse import unquote

import httpx

_log = logging.getLogger("neema.meta")

# Any Facebook link shape a customer might paste — share slugs, permalinks,
# story/photo pages, mobile hosts and the fb.watch / fb.me shorteners.
FB_LINK_RE = re.compile(
    r"https?://(?:www\.|m\.|web\.|mbasic\.)?"
    r"(?:facebook\.com|fb\.watch|fb\.me)/[^\s<>\"']+",
    re.I,
)

_CRAWLER_UA = "facebookexternalhit/1.1"
_CACHE_PREFIX = "linkprev:"
_CACHE_TTL = 7 * 24 * 3600


# A share URL ends at its token: /share/p/<tok>/ (or /r/, /v/, or no letter).
# Customers routinely type the next word straight onto a pasted link — the live
# data had ".../1D6dUaMrsm/bleu" and ".../1JajDZBQ55/I" — and the glued word
# turns a good link into a 404.
_SHARE_URL_RE = re.compile(
    r"^(https?://(?:www\.|m\.|web\.|mbasic\.)?facebook\.com/share/"
    r"(?:[prv]/)?[A-Za-z0-9]+/?)", re.I)


def find_facebook_link(text: str | None) -> str | None:
    """The first Facebook URL in a message, trimmed of trailing punctuation and
    of any word the customer ran straight into it."""
    m = FB_LINK_RE.search(text or "")
    if not m:
        return None
    url = m.group(0).rstrip(").,;!”\"'")
    share = _SHARE_URL_RE.match(url)
    return share.group(1) if share else url


def _post_id_from_url(url: str) -> str | None:
    """Graph's `<page>_<post>` id, when the resolved URL carries both halves.

    Read from the WHOLE unescaped URL, not just its top-level query: from a
    datacenter IP Facebook bounces the crawler to `/login/?next=<escaped
    story.php…>`, which still carries the ids — just one level down. Unquoting
    twice reaches them either way."""
    if not url:
        return None
    flat = url
    for _ in range(3):                     # nested encodings in `next=`
        un = unquote(flat)
        if un == flat:
            break
        flat = un
    story = re.search(r"[?&]story_fbid=(\d+)", flat)
    # `[?&]id=` so it can't match rdid= / fbid= / profile_id=.
    page = re.search(r"[?&]id=(\d+)", flat)
    if story and page:
        return f"{page.group(1)}_{story.group(1)}"
    return None


# A reel/video permalink: /reel/<id>/, /videos/<id>/, /watch/?v=<id>.
_VIDEO_ID_RE = re.compile(r"/(?:reel|videos)/(\d{6,})|[?&]v=(\d{6,})")


def _video_id_from_url(url: str) -> str | None:
    m = _VIDEO_ID_RE.search(url or "")
    return (m.group(1) or m.group(2)) if m else None


def _is_generic_title(title: str) -> bool:
    """A login/checkpoint wall renders the title 'Facebook' — worse than
    nothing, because it would have Neema confidently describe a post she never
    saw. Reels do this too: their page title is always just 'Facebook'."""
    t = (title or "").strip().lower().rstrip(".")
    return not t or t in (
        "facebook", "log in to facebook", "log into facebook",
        "facebook - log in or sign up", "watch", "error", "video",
    )


async def _fetch_video_context(video_id: str) -> dict | None:
    """Graph read for a reel/video node.

    The fields DIFFER from a post's — a video has description/permalink_url/
    picture, and asking a post's `message` of a video makes Meta reject the
    whole call, which is why this can't reuse fetch_post_context."""
    from app.core.config import settings
    if not settings.meta_page_token or not video_id:
        return None
    url = f"https://graph.facebook.com/{settings.meta_graph_version}/{video_id}"
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                url,
                params={"fields": "description,title,permalink_url,picture"},
                headers={"Authorization": f"Bearer {settings.meta_page_token}"},
            )
        if not resp.is_success:
            return None
        d = resp.json()
    except Exception:
        return None
    title = (d.get("description") or d.get("title") or "").strip()
    if not title:
        return None
    permalink = d.get("permalink_url") or ""
    if permalink.startswith("/"):
        permalink = f"https://www.facebook.com{permalink}"
    return {"title": title[:200], "caption": title[:1500], "permalink": permalink,
            "thumb": d.get("picture") or "", "post_id": video_id, "source": "graph"}


async def _fetch_url_node(link: str) -> dict | None:
    """Ask Graph what a link points at (its URL node), with the Page token.

    The last door for a link the crawler cannot open: `fb.watch/<code>` sends
    even Facebook's own crawler round a login loop from a server address
    (owner, 2026-12-07: "I can't open Facebook videos from my side" — the
    fetch raised on the twentieth redirect and Neema was told nothing).
    Graph resolves the same link to its object: when that is a video or reel
    of ours, the video node gives the real caption and cover picture;
    otherwise the object's own title and description are used."""
    from app.core.config import settings
    if not settings.meta_page_token or not link:
        return None
    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"https://graph.facebook.com/{settings.meta_graph_version}/",
                params={"id": link, "fields": "og_object{id,title,description,image}"},
                headers={"Authorization": f"Bearer {settings.meta_page_token}"},
            )
        if not resp.is_success:
            return None
        og = (resp.json() or {}).get("og_object") or {}
    except Exception:
        return None
    oid = str(og.get("id") or "")
    if oid:
        video = await _fetch_video_context(oid)
        if video:
            return video
    title = (og.get("description") or og.get("title") or "").strip()
    if not title or _is_generic_title(title):
        return None
    image = og.get("image")
    if isinstance(image, list):
        image = (image[0] or {}).get("url") if image and isinstance(image[0], dict) else ""
    return {"title": title[:200], "caption": title[:1500], "permalink": link,
            "thumb": image if isinstance(image, str) else "", "post_id": "",
            "source": "opengraph"}


def _og(html: str, prop: str) -> str:
    m = re.search(
        rf'<meta\s+property=["\']og:{prop}["\']\s+content=["\']([^"\']*)["\']',
        html or "", re.I)
    return _html.unescape(m.group(1) if m else "").strip()


def _title_from_html(html: str) -> str:
    """The <title> holds a truncated caption ("Bethany House - Welcome to…"),
    which beats og:title (just the page name) for telling posts apart."""
    m = re.search(r"<title>([^<]{0,300})</title>", html or "", re.I)
    if not m:
        return ""
    t = _html.unescape(m.group(1)).strip()
    # Strip the leading "<Page> - " so what's left is the caption itself.
    return re.sub(r"^[^-|]{1,60}\s+[-|]\s+", "", t).strip()


def _caption_from_permalink(url: str) -> str:
    """Facebook slugifies the caption into the permalink path — the last resort
    when Graph is closed to us and the page title is only 'Facebook'. Reels put
    it under /videos/, ordinary posts under /posts/."""
    m = re.search(r"/(?:posts|videos|reel)/([a-z0-9][a-z0-9-]{11,})/?", url or "", re.I)
    if not m:
        return ""
    slug = m.group(1)
    if slug.isdigit():            # a bare id is not a caption
        return ""
    words = slug.replace("-", " ").strip()
    return words[:1].upper() + words[1:] if words else ""


async def resolve_facebook_link(url: str, redis=None) -> dict | None:
    """What a shared Facebook link points at.

    Returns {title, permalink, thumb, post_id, source} or None when the link
    can't be opened at all. Never raises."""
    if not url:
        return None
    cache_key = f"{_CACHE_PREFIX}{url}"
    if redis is not None:
        try:
            hit = await redis.get(cache_key)
            if hit:
                return json.loads(hit)
        except Exception:
            pass

    out: dict | None = None
    try:
        # A link the crawler cannot open (a redirect loop, a timeout) is not
        # the end: Graph is asked about the link itself, below.
        final_url, html = url, ""
        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=20.0) as client:
                resp = await client.get(url, headers={"User-Agent": _CRAWLER_UA})
                final_url, html = str(resp.url), resp.text
        except Exception as exc:
            _log.info("shared link fetch failed for %s (%s) — asking Graph", url[:80],
                      type(exc).__name__)

        post_id = _post_id_from_url(final_url)
        if post_id:
            # Our own Page post — the Graph read gives the true caption + photo.
            from app.services.meta_send import fetch_post_context
            ctx = await fetch_post_context(post_id, "facebook")
            if ctx.get("title"):
                out = {"title": ctx["title"], "caption": ctx.get("caption") or ctx["title"],
                       "permalink": ctx.get("permalink") or final_url,
                       "thumb": ctx.get("thumb") or "", "post_id": post_id, "source": "graph"}

        if out is None:
            # Reels are the common share ("/share/r/…" → "/reel/<id>/") and need
            # the video node's own fields.
            vid = _video_id_from_url(final_url) or _video_id_from_url(_og(html, "url"))
            if vid:
                out = await _fetch_video_context(vid)

        if out is None and (not html or "/login" in final_url):
            # Nothing was read, or only a login wall: ask Graph what the link is.
            out = await _fetch_url_node(url)

        if out is None:
            # Someone else's post, or an id we can't read: use the crawler's own
            # metadata rather than telling the customer we're blind. A generic
            # title ("Facebook") is discarded at every step — better to stay
            # silent than to describe a post we never saw.
            permalink = _og(html, "url") or final_url
            title = next(
                (c for c in (_title_from_html(html),
                             _caption_from_permalink(permalink),
                             _og(html, "title"))
                 if c and not _is_generic_title(c)),
                "")
            if title:
                out = {"title": title[:200], "permalink": permalink,
                       "thumb": _og(html, "image"), "post_id": post_id or "",
                       "source": "opengraph"}
    except Exception as exc:
        _log.info("shared link resolve failed for %s: %s", url[:80], exc)
        return None

    try:
        from app.services import ai_budget
        await ai_budget.count("link_opened" if out else "link_not_opened",
                              "video" if ("fb.watch" in url or "/reel" in url or "/videos/" in url
                                          or "/watch" in url or "/share/v/" in url or "/share/r/" in url)
                              else "post", 1, redis)
    except Exception:
        pass
    if out is None:
        return None
    if redis is not None:
        try:
            await redis.setex(cache_key, _CACHE_TTL, json.dumps(out))
        except Exception:
            pass
    _log.info("shared link resolved (%s): %s", out["source"], out["title"][:60])
    return out


_OTHER_SOCIAL_RE = re.compile(
    r"https?://(?:www\.|m\.|vm\.)?(?:instagram\.com|tiktok\.com)/[^\s<>\"']+", re.I)


def _other_social_link(text: str | None) -> str | None:
    """An Instagram or TikTok link — answered only from our own records."""
    m = _OTHER_SOCIAL_RE.search(text or "")
    return m.group(0).rstrip(").,;!”\"'") if m else None


def recent_link(messages: list | None, last: int = 3) -> str | None:
    """The Facebook link in one of the customer's last few messages — for the
    turn whose own words carry none ("This please", sent as a reply to the
    link they pasted a moment ago)."""
    mine = [m for m in (messages or []) if isinstance(m, dict) and m.get("role") == "user"]
    for m in reversed(mine[-last:]):
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(str(b.get("text") or "") for b in c
                         if isinstance(b, dict) and b.get("type") == "text")
        url = find_facebook_link(c if isinstance(c, str) else "")
        if url:
            return url
    return None


async def _registered(redis, rec: dict | None, *, owner: str | None, channel: str | None,
                      question: str | None) -> str:
    """The verified block for one of our registered reels, or ""."""
    if not rec:
        return ""
    try:
        from app.services import product_records as pr
        return await pr.context(redis, rec, owner=owner or "facebook:_", channel=channel or "facebook",
                                question=question)
    except Exception:
        return ""


async def shared_link_context(text: str | None, redis=None, *, owner: str | None = None,
                              channel: str | None = None, question: str | None = None) -> str:
    """The system-prompt block describing a link the customer just shared.

    One of OUR registered reels (services/product_records) is answered from
    its verified record before the link is even opened: a year-old link to a
    reel needs no crawl, no Graph read and no model."""
    url = find_facebook_link(text) or _other_social_link(text)
    if not url:
        return ""
    from app.services import product_records as pr
    if pr.enabled():
        block = await _registered(redis, await pr.lookup(redis, url=url), owner=owner,
                                  channel=channel, question=question)
        if block:
            return block
    if not find_facebook_link(text):
        return ""
    info = await resolve_facebook_link(url, redis)
    if not info:
        return ""
    if pr.enabled() and info.get("post_id"):
        block = await _registered(redis, await pr.lookup(redis, post=("facebook", info["post_id"])),
                                  owner=owner, channel=channel, question=question)
        if block:
            return block
    # Only a Graph read proves the post is ours; Open Graph could be any page.
    ours = info.get("source") == "graph"
    whose = "this is OUR OWN Facebook post" if ours else "this is the post they linked"
    # The caption WHOLE (to 800 characters), never the 200-char title: a
    # caption's products can come after its opening line (owner, 2026-10-21).
    words = str(info.get("caption") or info.get("title") or "").strip()
    if len(words) > 800:
        words = words[:800].rsplit(" ", 1)[0] + "…"
    block = (f"\n\nTHE LINK THEY JUST SHARED — you CAN see it, {whose}, "
             "opened for you:\n"
             f'  "{words}"\n')
    if info.get("permalink"):
        block += f"  ({info['permalink']})\n"
    if ours and info.get("post_id"):
        # Our own post: the SAME identity every comment under it gets — so a
        # shared link is never identified differently from the post itself.
        try:
            from app.agent.runtime import _post_identity, identity_trusted_record
            known = await _post_identity(redis, "facebook", {
                "post_id": info["post_id"], "title": info.get("title") or "",
                "caption": info.get("caption") or "", "thumb": info.get("thumb") or ""})
            if identity_trusted_record(known):
                block += (f"  OUR RECORDS: this post shows our \"{known['name']}\" — "
                          "that is the product; find it with search_catalog for its price.\n")
        except Exception:
            pass
    block += ("Treat it exactly like a photo they sent: name the product it "
              "shows, price it from the catalogue, and carry on. NEVER say you "
              "cannot open a link or ask them to describe it in words.")
    return block
