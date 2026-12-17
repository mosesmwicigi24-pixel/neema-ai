"""Staff actions for contact records Neema could not reconcile safely."""
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.permissions import permissions_of
from app.database import get_db
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.person import Person
from app.routers.admin import get_current_agent
from app.services import hub_contacts as sync
from app.services.state_lock import lock_for_write

router = APIRouter()


async def _allow(db, agent):
    if not {"view_conversations", "view_crm", "edit_crm"} <= await permissions_of(db, agent):
        raise HTTPException(403, "Contact review requires CRM editing access")


def _threads():
    return select(Conversation.id).where(
        Conversation.person_id == Person.id,
        Conversation.channel.in_(sync.PRIVATE_CHANNELS),
    ).order_by(Conversation.last_message_at.desc().nulls_last()).limit(1).correlate(Person).scalar_subquery()


@router.get("/contact-confirmations")
async def list_confirmations(
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    await _allow(db, agent)
    if not sync.enabled():
        return {"enabled": False, "items": [], "more": False}
    thread = _threads()
    state = Person.state[sync.KEY]
    rows = (await db.execute(select(Person.id, state, thread).where(
        Person.merged_into_id.is_(None), state["status"].astext.in_(sync.REVIEW), thread.is_not(None)
    ).order_by(Person.updated_at.desc(), Person.id).offset(offset).limit(41))).all()
    return {"enabled": True, "more": len(rows) > 40, "items": [
        {"id": str(person_id), "conversation_id": str(thread_id),
         "name": claim["name"], "phone": claim.get("phone"), "hub_name": claim.get("hub_name"),
         "status": claim["status"], "revision": claim["revision"]}
        for person_id, claim, thread_id in rows[:40]
    ]}


class ContactReview(BaseModel):
    revision: UUID
    use_hub_contact: bool = False


@router.post("/contact-confirmations/{person_id}/retry")
async def retry_confirmation(
    person_id: UUID,
    body: ContactReview,
    db: AsyncSession = Depends(get_db),
    agent: Agent = Depends(get_current_agent),
):
    await _allow(db, agent)
    if not sync.enabled():
        raise HTTPException(404, "Contact sync is disabled")
    person = await lock_for_write(db, await db.get(Person, person_id))
    thread_id = await db.scalar(select(_threads()).select_from(Person).where(Person.id == person_id))
    if person is None or person.merged_into_id or not thread_id:
        raise HTTPException(404, "Contact not found")
    claim = person.state.get(sync.KEY) or {}
    if claim.get("revision") != str(body.revision) or claim.get("status") not in sync.REVIEW:
        raise HTTPException(409, "Contact changed. Refresh before reviewing.")
    if body.use_hub_contact:
        if claim["status"] != "verify_name" or not claim.get("confirmation"):
            raise HTTPException(409, "There is no unique Hub contact to confirm")
        sync._set(person, status="pending", confirmed_by=str(agent.id), revision=str(uuid4()),
                  attempts=0, next_attempt=sync._now().isoformat())
    else:
        conversation = await db.get(Conversation, thread_id)
        await sync.observe(db, person_id, channel=conversation.channel, retry=True)
    await db.commit()
    return {"ok": True}
