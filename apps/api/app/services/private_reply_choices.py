"""Resolve a customer's choice from the ordered catalogue options they actually saw."""
import json
import re
from unicodedata import normalize

KEY = "private_reply_choices"
_OPTION_LINE = re.compile(r"^\s*(?:[-•*]|\d+[.)])\s+(.+?)\s*$")
_PRICE = re.compile(r"(?:\$|\bUSD\b|\bKES\b|\bKSh\b)\s*\d", re.I)
_INQUIRY = re.compile(
    r"\b(?:price|prices|cost|how much|quote|dimensions|measurements?|before (?:i |we )?decid\w*|"
    r"not (?:sure|ready|buying)|don['’]t|do not|giá|bao nhiêu|kích thước|chưa|bei|gharama)\b",
    re.I,
)
_QUESTION = re.compile(r"^(?:what|which|how|can|could|is|are|do|does|where|when)\b", re.I)
_BUY = r"(?:i (?:want|need|choose|would like|will take)|i['’]ll take|send me|nataka|(?:mình|tôi|em) (?:chọn|lấy|muốn mua))"
_ORDINALS = (
    r"(?:the )?first(?: (?:one|item|option))?|(?:option )?1|món (?:đầu tiên|thứ nhất)|cái đầu tiên",
    r"(?:the )?second(?: (?:one|item|option))?|(?:option )?2|món thứ hai|cái thứ hai",
    r"(?:the )?third(?: (?:one|item|option))?|(?:option )?3|món thứ ba|cái thứ ba",
    r"(?:the )?fourth(?: (?:one|item|option))?|(?:option )?4|món thứ tư",
    r"(?:the )?fifth(?: (?:one|item|option))?|(?:option )?5|món thứ năm",
)


def _plain(text: str) -> str:
    return " ".join(normalize("NFC", text).casefold().split())


def is_inquiry(text: str) -> bool:
    text = _plain(text)
    return bool(_INQUIRY.search(text) or _QUESTION.match(text) or "?" in text)


def _named(text: str, name: str):
    return re.search(r"(?<!\w)" + re.escape(_plain(name)) + r"(?!\w)", _plain(text))


def quoted_choices(answer: str, products: list[dict]) -> dict:
    """Only catalogue rows explicitly named in the sent wording can be selected.

    Ordinals require a complete ordered list. Prose or a line with two matching
    products can still support an explicit name, but cannot establish an order.
    """
    distinct = {row["slug"]: {"name": row["name"], "slug": row["slug"],
                               **{key: row[key] for key in ("hub_product_id", "sku", "variant_id", "variant_sku", "variant_label")
                                  if row.get(key) is not None}}
                for row in products if row.get("slug") and row.get("name")}
    named = [(match.start(), item) for item in distinct.values()
             if (match := _named(answer, item["name"]))]
    named.sort(key=lambda pair: pair[0])
    ordered = []
    for line in answer.splitlines():
        match = _OPTION_LINE.fullmatch(line)
        if not match or not _PRICE.search(line):
            continue
        hits = [item for item in distinct.values() if _named(match[1], item["name"])]
        if len(hits) != 1 or hits[0] in ordered:
            return {"options": [item for _, item in named], "ordered": False}
        ordered.extend(hits)
    if len(ordered) > 1 and len(ordered) == len(named):
        return {"options": ordered, "ordered": True}
    return {"options": [item for _, item in named], "ordered": False}


def select_choice(text: str, quote: dict) -> dict | None:
    if is_inquiry(text):
        return None
    words = _plain(text).strip(" .!…")
    options = quote.get("options") or []
    choice = re.sub(rf"^(?:{_BUY})\s+", "", words)
    choice = re.sub(r"\s+(?:please|ạ)$", "", choice).removeprefix("the ")
    matches = [item for item in options if choice == _plain(item["name"])]
    if len(matches) == 1:
        return matches[0]
    if quote.get("ordered"):
        for index, pattern in enumerate(_ORDINALS[:len(options)]):
            if re.fullmatch(pattern, choice):
                return options[index]
    return None


def context_for_turn(seen: dict, page_id: str | None, text: str, facts: dict | None) -> tuple[dict | None, dict | None]:
    quote = seen.get(KEY)
    if not isinstance(quote, dict) or not page_id or quote.get("page_id") != str(page_id):
        return None, None
    from app.services.active_product import changed_subject, kinds
    options = quote.get("options") or []
    previous = {"kinds": sorted(set().union(*(kinds(item.get("name") or "") for item in options)))}
    if len(options) == 1:
        previous["name"] = options[0].get("name")
    # A new item in a question is a topic switch, not order acceptance.
    if select_choice(text, quote) is None and changed_subject(text, previous):
        return None, None
    selection = select_choice(text, quote)
    if facts is not None:
        facts[KEY] = quote
        facts["private_reply_selection"] = selection
    return quote, selection



def notes_for_turn(quote: dict, selection: dict | None) -> list[str]:
    notes = []
    offer = quote.get("offer")
    if offer:
        # The regular transcript drops a leading assistant turn. On a Page
        # private reply that offer precedes the customer's first Messenger DM.
        notes.append("Earlier private offer from our Page, quoted as conversation history: "
                     + json.dumps(offer, ensure_ascii=False))
    if selection:
        notes.append(
            f'The customer selected "{selection["name"]}" from the options just sent. '
            "Respond about that verified catalogue item. The application will add the product "
            "page if available. Do not supply links or say an order has been placed.")
    else:
        notes.append(
            "The customer has not selected a product from our private quote. Answer their "
            "question, or clarify which item they mean. Do not send a product or checkout "
            "link, place an order, or interpret an item mentioned in a price question as a choice.")
    return notes
