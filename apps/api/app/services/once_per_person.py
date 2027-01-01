"""Durable, atomic one-time interaction reservations across linked people."""

from sqlalchemy import String, cast, select
from sqlalchemy.dialects.postgresql import insert

from app.models.app_setting import AppSetting
from app.models.person import Person


async def reserve(db, person_id, prefix: str) -> bool:
    # The existing settings table gives a durable unique key. The atomic insert
    # also prevents two linked channels from reserving the same one-time interaction concurrently.
    claim = insert(AppSetting).values(id=f"{prefix}{person_id}", value="reserved").on_conflict_do_nothing()
    return await db.scalar(claim.returning(AppSetting.id)) is not None


async def already_reserved(db, person_id, prefix: str) -> bool:
    if await db.get(AppSetting, f"{prefix}{person_id}") is not None:
        return True
    # An identity with a previous reservation can subsequently be merged into this
    # person. Its original reservation still counts, including chained merges.
    merged = select(Person.id).where(Person.merged_into_id == person_id).cte(recursive=True)
    merged = merged.union(select(Person.id).join(merged, Person.merged_into_id == merged.c.id))
    existing = select(AppSetting.id).join(merged, AppSetting.id == prefix + cast(merged.c.id, String)).limit(1)
    return await db.scalar(existing) is not None

