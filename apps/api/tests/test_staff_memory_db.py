"""Staff memory uses existing note versions and exact linked identities."""
import asyncio
import uuid

import sqlalchemy as sa

from tests import test_team_note_db as team_notes
from tests.test_security_db import _as

env, fresh_db, pytestmark, WA = team_notes.env, team_notes.fresh_db, team_notes.pytestmark, team_notes.WA


def url(conv):
    return f"/api/admin/conversations/{conv}/staff-memory"


def save(env, conv, text, version=None, hold=False, agent="ann"):
    return env.client.put(url(conv), json={"text": text, "expected_version": version,
                                           "hold_payment_reminders": hold}, headers=_as(env.ids[agent]))


def test_staff_memory_versions_private_note_and_correction(env):
    from app.database import AsyncSessionLocal
    from app.services import staff_memory
    from app.agent.runtime import _history

    cid = env.ids["conv"]
    headers = _as(env.ids["ann"])
    initial = env.client.get(url(cid), headers=headers)
    assert initial.status_code == 200
    assert initial.json()["version"] is None
    private = env.client.put(f"/api/admin/conversations/{cid}/team-note", json={"text": "private staff note"}, headers=headers)
    assert private.status_code == 200
    r = save(env, cid, "KES 400 refunded on 28 Dec; second payment still needs checking.", hold=True)
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["hold_payment_reminders"] and first["by_name"] == "Ann Wanjiru"

    async def check():
        async with AsyncSessionLocal() as db:
            memory = await staff_memory.by_handle(db, "whatsapp", WA)
            context = staff_memory.context(memory)
            assert "KES 400 refunded" in context
            assert "staff-reported" in context and "private staff note" not in context
            assert staff_memory.holds_payment_reminders(memory)
            history = await _history(db, WA)
            assert not any("KES 400 refunded" in str(m) for m in history)
    asyncio.run(check())

    corrected = save(env, cid, "KES 400 refund completed; both payments reconciled.", first["version"], agent="ben")
    assert corrected.status_code == 200, corrected.text
    second = corrected.json()
    assert second["by_name"] == "Ben Otieno" and not second["hold_payment_reminders"]
    stale = save(env, cid, "Obsolete claim", first["version"])
    assert stale.status_code == 409
    assert stale.json()["detail"]["current"] == second
    cleared = save(env, cid, "", second["version"])
    assert cleared.status_code == 200 and cleared.json()["text"] == ""
    assert env.client.get(url(cid), headers=headers).json()["version"] == cleared.json()["version"]
    assert save(env, cid, "", cleared.json()["version"], hold=True).status_code == 422
    assert save(env, cid, "x"*1001, cleared.json()["version"]).status_code == 422
    assert env.client.put(url(cid), json={"text":"missing version"}, headers=headers).status_code == 422
    assert env.client.get(url(cid)).status_code in (401,403)


def test_exact_link_shared_version_and_unlink(env):
    from app.database import AsyncSessionLocal
    from app.models.conversation import Conversation
    from app.models.person import Person, Identity
    from app.services import staff_memory

    cid=uuid.UUID(env.ids["conv"])
    async def setup():
        async with AsyncSessionLocal() as db:
            person=Person(display_name="Fictional linked customer")
            other=Person(display_name="Fictional unrelated customer")
            db.add_all([person,other])
            await db.flush()
            conv=await db.get(Conversation,cid)
            conv.person_id=person.id
            sibling=Conversation(channel="messenger",external_id="fictional-meta-linked",person_id=person.id)
            stranger=Conversation(channel="instagram",external_id="fictional-unrelated",person_id=other.id)
            weak=Conversation(channel="messenger",external_id="fictional-weak",person_id=person.id)
            db.add_all([sibling,stranger,weak])
            await db.flush()
            db.add_all([
                Identity(channel="whatsapp",external_id=WA,person_id=person.id,confidence="deterministic"),
                Identity(channel=sibling.channel,external_id=sibling.external_id,person_id=person.id,confidence="deterministic"),
                Identity(channel=stranger.channel,external_id=stranger.external_id,person_id=other.id,confidence="deterministic"),
                Identity(channel=weak.channel,external_id=weak.external_id,person_id=person.id,confidence="weak"),
            ])
            await db.commit()
            return sibling.id,stranger.id,weak.id,other.id
    sibling,stranger,weak,other=asyncio.run(setup())
    first=save(env,cid,"Refund recorded by staff",hold=True).json()
    headers=_as(env.ids["ben"])
    assert env.client.get(url(sibling),headers=headers).json()["version"]==first["version"]
    assert env.client.get(url(stranger),headers=headers).json()["version"] is None
    assert env.client.get(url(weak),headers=headers).json()["version"] is None
    second=save(env,sibling,"Refund checked; follow-ups allowed",first["version"],agent="ben").json()
    assert env.client.get(url(cid),headers=headers).json()["version"]==second["version"]
    assert save(env,cid,"stale",first["version"]).status_code==409

    async def detach():
        async with AsyncSessionLocal() as db:
            conv=await db.get(Conversation,sibling)
            conv.person_id=other
            identity=(await db.execute(sa.select(Identity).where(Identity.channel==conv.channel,Identity.external_id==conv.external_id))).scalar_one()
            identity.person_id=other
            await db.commit()
            row=await staff_memory.by_handle(db,"whatsapp",WA)
            assert row.text=="Refund recorded by staff"
            assert staff_memory.holds_payment_reminders(row)
    asyncio.run(detach())


def test_staff_memory_permissions_and_simultaneous_edit(env):
    from concurrent.futures import ThreadPoolExecutor
    cid=env.ids["conv"]
    readonly=str(uuid.uuid4())
    eng=sa.create_engine(env.db_url)
    with eng.begin() as conn:
        conn.execute(sa.text("INSERT INTO agents (id,name,email,password_hash,role,is_available,is_superuser,active_convs,created_at) "
                             "VALUES (:id,'Read only','readonly-memory@example.invalid','x','readonly',TRUE,FALSE,0,NOW())"), {"id":readonly})
    eng.dispose()
    assert env.client.get(url(cid),headers=_as(readonly)).status_code==403
    assert env.client.put(url(cid),headers=_as(readonly),json={"text":"forbidden", "expected_version":None}).status_code==403
    first=save(env,cid,"Initial memory").json()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a=pool.submit(save,env,cid,"New version Ann",first["version"],False,"ann")
        b=pool.submit(save,env,cid,"New version Ben",first["version"],False,"ben")
        statuses=sorted([a.result().status_code,b.result().status_code])
    assert statuses==[200,409]


def test_actual_reply_receives_staff_facts_but_not_private_note(env, monkeypatch):
    import types
    from app.database import AsyncSessionLocal
    from app.agent import runtime
    from app.core.config import settings

    cid=env.ids["conv"]
    headers=_as(env.ids["ann"])
    env.client.put(f"/api/admin/conversations/{cid}/team-note",json={"text":"private-never-to-model"},headers=headers)
    saved=save(env,cid,"KES 400 refunded on 28 Dec; other payment unconfirmed",hold=True)
    assert saved.status_code==200
    monkeypatch.setattr(settings,"hub_api_token","")
    seen=[]
    class RecordingLLM:
        async def complete(self,*,system,messages,tools,**kwargs):
            seen.append(str(messages))
            return types.SimpleNamespace(text="I have the update on your refund.",tool_calls=[],assistant_content=[],usage={})
    async def run():
        async with AsyncSessionLocal() as db:
            await runtime.run_turn(db,None,WA,"Please update me on the refund.",RecordingLLM(),read_only=True)
    asyncio.run(run())
    assert seen
    assert any("KES 400 refunded" in msg and "CURRENT STAFF CUSTOMER UPDATE" in msg for msg in seen)
    assert all("private-never-to-model" not in msg for msg in seen)
