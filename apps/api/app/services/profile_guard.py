"""What staff have confirmed about a customer stays as staff left it.

The gap (panel report, 2026-11-28): a role, a ministry or a location typed by
a colleague in the panel was overwritten the next time Neema's capture tools
ran — her reading of a chat replaced a person's deliberate correction.

A staff edit of one of these fields is marked on the record
(`state["staff_confirmed"][field] = {"by", "at"}` — on the person when there
is one, and on the user row). Neema's tools read the mark and leave the field
alone; only another staff edit changes it. Clearing a field in the panel
clears its mark, so Neema may fill it again.

Tags: a tag a colleague REMOVED is remembered (`state["tags_removed"]`) so
the automatic country tag does not put it back.
"""
from __future__ import annotations

from datetime import datetime, timezone

CONTACT_FIELDS = {
    "city": 120, "region": 120, "address_line1": 200, "address_line2": 200,
    "postal_code": 32, "alternate_phone": 30, "delivery_location": 200,
}
CAPTURE_FIELDS = {
    "email": 200,
    **{field: limit for field, limit in CONTACT_FIELDS.items() if field != "alternate_phone"},
}
FIELDS = ("role", "organization", "location", *CAPTURE_FIELDS)
KEY = "staff_confirmed"


def mark(state: dict | None, fields: dict, by: str | None) -> dict:
    """A copy of `state` with these staff edits recorded. `fields` maps a
    field to the value staff set; an empty value removes the mark."""
    st = dict(state or {})
    marks = dict(st.get(KEY) or {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for f, val in (fields or {}).items():
        if f not in FIELDS or val is None:
            continue
        if str(val).strip():
            marks[f] = {"by": by or "staff", "at": now}
        else:
            marks.pop(f, None)
    if marks:
        st[KEY] = marks
    else:
        st.pop(KEY, None)
    return st


def confirmed(field: str, *states) -> bool:
    """Has staff confirmed this field, on any of these records?"""
    return any(isinstance(s, dict) and field in (s.get(KEY) or {}) for s in states)


def tags_after_edit(state: dict | None, new_tags: list) -> dict:
    """A copy of `state` with the tag list staff saved, remembering which
    tags they took off (and forgetting any they put back)."""
    st = dict(state or {})
    old = [str(t or "").strip() for t in (st.get("tags") or [])]
    new = [str(t or "").strip() for t in (new_tags or [])]
    low_new = {t.lower() for t in new if t}
    removed = {str(t).lower() for t in (st.get("tags_removed") or [])}
    removed |= {t.lower() for t in old if t and t.lower() not in low_new}
    removed -= low_new
    st["tags"] = list(new_tags or [])
    if removed:
        st["tags_removed"] = sorted(removed)
    else:
        st.pop("tags_removed", None)
    return st


def tag_removed(state: dict | None, tag: str | None) -> bool:
    return bool(tag) and str(tag).strip().lower() in {
        str(t).lower() for t in ((state or {}).get("tags_removed") or [])}
