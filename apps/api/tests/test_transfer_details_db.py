"""MoneyGram / Western Union on a real Postgres: which order the details are
for (owner, 2026-12-07). Skips without a reachable Postgres."""
import asyncio
from datetime import datetime, timedelta, timezone

import app.main  # noqa: F401
from tests import test_calls_db as _calls, test_security_db as _sec

fresh_db, world, env = _sec.fresh_db, _calls.world, _calls.env
pytestmark = _calls.pytestmark

ZM = "260971234567"


def test_the_details_follow_the_newest_open_order_abroad(env, world):
    from app.models.conversation import Conversation
    from app.models.order_event import OrderEvent
    from app.services import transfer_details as td

    async def go():
        now = datetime.now(timezone.utc)
        async with env.maker() as db:
            db.add(Conversation(wa_id=ZM, channel="whatsapp"))
            db.add_all([
                OrderEvent(id="o_old", wa_id=ZM, hub_order_number="BH-1", currency="USD",
                           created_at=now - timedelta(days=30)),                        # too old
                OrderEvent(id="o_paid", wa_id=ZM, hub_order_number="BH-2", currency="USD",
                           payment_status="paid", created_at=now - timedelta(days=2)),
                OrderEvent(id="o_kes", wa_id=ZM, hub_order_number="BH-3", currency="KES",
                           created_at=now - timedelta(days=1)),                         # M-Pesa
                OrderEvent(id="o_open", wa_id=ZM, hub_order_number="BH-4", currency="USD",
                           created_at=now - timedelta(days=3)),
            ])
            await db.commit()
        async with env.maker() as db:
            conv, order = await td._open_order(db, "whatsapp", ZM)
            assert conv is not None and order.id == "o_open"

            sent, saved = [], []

            async def send(t):
                sent.append(t)
                return "wamid.x"

            async def save(t, wid):
                saved.append(t)
            out = await td.after_reply(db, None, "whatsapp", ZM, "I'll pay with Western Union",
                                       send=send, save=save)
            assert out == "sent" and "#BH-4" in sent[0]
        async with env.maker() as db:
            from sqlalchemy import select
            from app.models.message import Message
            notes = (await db.execute(select(Message).where(Message.media_type == "note"))).scalars().all()
            assert any("order #BH-4" in (n.text or "") for n in notes)
    asyncio.run(go())
