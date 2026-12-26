"""The Hub directory sees saved contacts without reading messages or merging people."""
import asyncio

import pytest
from fastapi import HTTPException, Response
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.conversation import Conversation
from app.models.person import Person, Identity, Identifier
from app.models.production_enquiry import ProductionEnquiry
from app.models.user import User
from app.routers import analytics
from tests.test_security_db import _reachable, _sync_url, fresh_db  # noqa: F401

pytestmark = pytest.mark.skipif(not _sync_url() or not _reachable(_sync_url()), reason="needs PostgreSQL")


def test_saved_phone_roster_covers_legacy_and_new_contacts_without_messages(fresh_db, monkeypatch):  # noqa: F811
    key = "directory-secret-" + "x" * 32
    monkeypatch.setattr(analytics.settings, "customer_directory_key", key)
    assert analytics.verify_customer_directory_key(key) is None
    with pytest.raises(HTTPException) as denied:
        analytics.verify_customer_directory_key("wrong")
    assert denied.value.status_code == 401

    async def run():
        engine = create_async_engine(fresh_db.replace("postgresql+psycopg2://", "postgresql+asyncpg://"), poolclass=NullPool)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with maker() as db:
                person = Person(display_name="Fictional saved contact", state={"reported_contact": {"phone": {"value": "+256712345678"}}})
                other = Person(display_name="Fictional second contact")
                db.add_all([person, other])
                await db.flush()
                merged = Person(display_name="Deleted merge", merged_into_id=person.id)
                db.add(merged)
                await db.flush()
                db.add_all([
                    Identity(person_id=person.id, channel="whatsapp", external_id="254712345678"),
                    Identity(person_id=person.id, channel="messenger", external_id="12345678901234567"),
                    Identity(person_id=other.id, channel="messenger", external_id="491512345678901"),
                    User(person_id=other.id, wa_id="491512345678901", phone="491512345678901", name="Platform ID"),
                    Identifier(person_id=person.id, type="phone", value="+254712345678"),
                    User(person_id=person.id, wa_id="254712345678", phone="0712345678", name="Fictional legacy"),
                    Identity(person_id=other.id, channel="whatsapp", external_id="254712345679"),
                    Identifier(person_id=other.id, type="phone", value="254712345678"),
                    Identity(person_id=merged.id, channel="whatsapp", external_id="254712345676"),
                    User(wa_id="254712345677", name="Unlinked legacy"),
                    Conversation(channel="whatsapp", external_id="254712345675", wa_id="254712345675"),
                    ProductionEnquiry(customer_name="Web enquiry", phone="+254712345674"),
                ])
                await db.commit()
                response = Response()
                payload = await analytics.customer_directory(response, db, None)
                rows = payload["contacts"]
                own = [row for row in rows if row["person_id"] == str(person.id)]
                assert {row["phone"] for row in own} == {"+254712345678", "+256712345678"}
                assert all(set(row["channels"]) == {"whatsapp", "messenger"} for row in own)
                assert len([row for row in rows if row["phone"] == "+254712345678"]) == 2
                assert not any(row["phone"] == "+254712345676" for row in rows)
                assert not any("12345678901234567" in row["phone"] or "491512345678901" in row["phone"] for row in rows)
                assert {"+254712345677", "+254712345675", "+254712345674"} <= {row["phone"] for row in rows}
                assert payload["count"] == len(rows)
                assert response.headers["cache-control"] == "no-store"
                assert all(set(row) == {"source_key", "person_id", "phone", "name", "channels", "first_seen", "last_seen"} for row in rows)
        finally:
            await engine.dispose()
    asyncio.run(run())


def test_contact_directory_is_disabled_without_key(monkeypatch):
    monkeypatch.setattr(analytics.settings, "customer_directory_key", "")
    with pytest.raises(HTTPException) as unavailable:
        analytics.verify_customer_directory_key("anything")
    assert unavailable.value.status_code == 503
