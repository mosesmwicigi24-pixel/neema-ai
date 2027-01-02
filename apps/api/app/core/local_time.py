"""Shared East Africa time calculation for operator scheduling."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def nairobi_hour(utc_now: datetime) -> int:
    """Nairobi hour from the existing UTC timestamp contract (UTC+3, no DST)."""
    return (utc_now + timedelta(hours=3)).hour


def utc_aware(value: datetime | None) -> datetime | None:
    """Interpret naive stored timestamps as UTC; leave existing offsets unchanged."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value
