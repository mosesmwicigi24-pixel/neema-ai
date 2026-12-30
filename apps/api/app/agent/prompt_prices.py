"""Static instructions contain sales policy and no product price table."""
from __future__ import annotations

import re

MONEY_RE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|(?:KES|ZMW|USD)\s?\d[\d,]*(?:\.\d+)?")


def unlisted(text: str) -> list[str]:
    """Guard against introducing fixed product prices into instructions."""
    allowed = (
        "KES 2,500 to our",  # historical payment story
        "mostly KES 350 within Kenya",  # delivery policy
        '"KES 0"',  # missing-price guard
        "4.5 is $4.50",  # numeric formatting guidance
    )
    for fragment in allowed:
        text = re.sub(r"\s+".join(re.escape(w) for w in fragment.split()), "", text)
    return [match.group() for match in MONEY_RE.finditer(text)]


def status() -> dict:
    return {"examples": 0, "from_hub": 0, "as_written": 0,
            "commercial_prices": "current Hub search results"}
