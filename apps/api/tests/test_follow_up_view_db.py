"""The follow-up view reads the exact thread and permission-scoped evidence."""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import sqlalchemy as sa

from app.services.follow_up import order_check, stamp
from app.services.inbound_kinds import public_meta
from tests.test_security_db import client, fresh_db, pytestmark, world, _as  # noqa: F401


def test_follow_up_view(fresh_db, client, world):  # noqa: F811
    thread, other_thread, question, foreign, hub_reply, team_reply, update, latest = [
        str(uuid4()) for _ in range(8)
    ]
    hub = order_check(37, {
        "order_number": "BH-37", "status": "processing",
        "payment_status": "partially_paid", "total_amount": "220", "payment_url": "secret",
    })
    team = {"name": "Mary", "text": "The crest fits on the smaller sleeve."}
    hub_evidence = stamp([question, foreign], hub=hub)
    assert public_meta(hub_evidence) is None
    engine = sa.create_engine(fresh_db)
    with engine.begin() as conn:
        conn.execute(sa.text(
            "INSERT INTO conversations (id, channel, external_id, intercept_mode, status, created_at, updated_at) "
            "VALUES (:thread, 'messenger', 'sample1', 'ai', 'open', NOW(), NOW()), "
            "(:other, 'messenger', 'sample2', 'ai', 'open', NOW(), NOW())"
        ), {"thread": thread, "other": other_thread})
        # An empty custom list falls back to the legacy role's defaults.
        conn.execute(sa.text("UPDATE agents SET custom_permissions = CAST(:perms AS jsonb) WHERE id = :id"),
                     {"perms": '["view_reports"]', "id": world["empty"]})
        now = datetime.now(timezone.utc)
        table = sa.Table("messages", sa.MetaData(), autoload_with=conn)
        for i, (mid, cid, direction, sender, text, raw) in enumerate([
            (question, thread, "inbound", "user", "How is my robe coming along?", None),
            (foreign, other_thread, "inbound", "user", "Different customer", None),
            (hub_reply, thread, "outbound", "ai", "Your robe is in production.",
             hub_evidence | {"delivery": {"status": "unknown"}}),
            (team_reply, thread, "outbound", "ai", "The crest fits.",
             stamp([question], team=team, hub=hub)),
            (update, thread, "outbound", "ai", "Your order has shipped.",
             {"source": "hub_events", "action_kind": "order.shipped", "reference": "BH-38", "hub_order_id": 38}),
            (latest, thread, "inbound", "user", "What is the delivery estimate?", None),
        ]):
            conn.execute(table.insert().values(id=mid, conversation_id=cid, channel="messenger",
                         sender=sender, direction=direction, text=text, raw_meta=raw,
                         created_at=now + timedelta(seconds=i)))
    engine.dispose()

    path = f"/api/admin/conversations/{thread}/follow-up"
    response = client.get(path, headers=_as(world["admin"]))
    assert response.status_code == 200, response.text
    body = response.json()
    dispatch, combined, checked = body["exchanges"]
    assert dispatch["kind"] == "hub_update" and not dispatch["questions"]
    assert dispatch["hub"]["id"] == 38
    assert combined["team"] == team and combined["hub"] == hub
    assert [m["id"] for m in checked["questions"]] == [question]
    assert checked["reply"]["delivery"] == "unknown"
    assert checked["hub"] == hub and "payment_url" not in hub and "total_amount" not in hub
    assert body["latest_customer"]["id"] == latest

    restricted = client.get(path, headers=_as(world["lead"]))
    assert restricted.status_code == 200
    only = restricted.json()["exchanges"]
    assert len(only) == 1 and only[0]["team"] == team and only[0]["hub"] is None
    assert client.get(path, headers=_as(world["empty"])).status_code == 403
    assert client.get(f"/api/admin/conversations/{uuid4()}/follow-up", headers=_as(world["admin"])).status_code == 404
