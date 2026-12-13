"""Only use explicit profile pictures. Never use status, message or post media."""
from urllib.parse import parse_qsl, urlsplit


def meta_photo(value) -> str | None:
    if not isinstance(value, str) or not value.startswith("https://") or len(value) > 8192:
        return None
    if "\\" in value or any(ch.isspace() or ord(ch) < 32 for ch in value):
        return None
    try:
        url = urlsplit(value)
        if url.username is not None or url.port is not None or not url.path or url.fragment:
            return None
        host = url.hostname or ""
        if not (host.endswith((".fbcdn.net", ".cdninstagram.com", ".fbsbx.com"))
                or host in {"lookaside.facebook.com", "fbcdn-profile-a.akamaihd.net"}):
            return None
        if any(k.lower() in {"access_token", "appsecret_proof", "app_secret"}
               for k, _ in parse_qsl(url.query, keep_blank_values=True)):
            return None
    except ValueError:
        return None
    return value


def author_photo(author: dict) -> str | None:
    """A signed comment may include an author picture. Ignore silhouettes."""
    picture = author.get("picture")
    data = picture.get("data") if isinstance(picture, dict) else None
    if isinstance(data, dict) and not data.get("is_silhouette"):
        return meta_photo(data.get("url"))
    return meta_photo(author.get("profile_pic"))


def conversation_photo(conversation, identities) -> str | None:
    """Prefer this handle. Never guess between people, Pages or competing photos."""
    exact = next((i for i in identities if i.person_id == conversation.person_id
                  and i.channel == conversation.channel and i.external_id == conversation.external_id), None)
    if not exact:
        return None
    raw = exact.raw_profile or {}
    own = meta_photo(raw.get("profile_pic"))
    if own or exact.confidence != "deterministic" or "profile_pic" in raw:
        return own
    candidates = set()
    for ident in identities:
        if ident.person_id != exact.person_id or ident.confidence != "deterministic":
            continue
        other = ident.raw_profile or {}
        pic = meta_photo(other.get("profile_pic"))
        if not pic:
            continue
        if {ident.channel, exact.channel} == {"facebook", "messenger"}:
            if (ident.external_id != exact.external_id or not raw.get("page_id")
                    or other.get("page_id") != raw["page_id"]):
                continue
        elif exact.channel != "whatsapp" or ident.channel not in {"messenger", "instagram", "facebook"}:
            continue
        candidates.add(pic)
    return next(iter(candidates)) if len(candidates) == 1 else None
