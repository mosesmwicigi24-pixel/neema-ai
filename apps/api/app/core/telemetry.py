"""Stable, shared labels for existing AI telemetry namespaces."""
from __future__ import annotations


def telemetry_slug(value: str | None) -> str:
    """Preserve the historical key-label normalization for budget and cache metrics."""
    return "".join(ch if ch.isalnum() or ch in "-_." else "-"
                   for ch in str(value or "other").lower())[:40] or "other"


def parse_integer_tally(raw: dict) -> dict:
    """Read the established Redis hash labels without changing its namespace."""
    out: dict = {}
    for key, value in raw.items():
        key = key.decode() if isinstance(key, bytes) else str(key)
        value = value.decode() if isinstance(value, bytes) else value
        try:
            out[key] = int(value)
        except (TypeError, ValueError):
            pass
    return out
