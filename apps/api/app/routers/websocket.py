from fastapi import APIRouter, WebSocket, WebSocketDisconnect
import redis.asyncio as aioredis
from redis.exceptions import RedisError
import asyncio
import json
import logging

from app.core.media_urls import sign_ws_text

from app.services.call_log import frame_is_for
router = APIRouter()
_log = logging.getLogger("neema.ws")

# Map: conversation_id → set of connected WebSocket clients
active_connections: dict[str, set[WebSocket]] = {}

# Close code for a refused handshake (4000–4999 are the application's own):
# the clients treat any close as "reconnect later"; this one also tells a
# person reading the logs why.
WS_UNAUTHORIZED = 4401


async def _authorised(token: str | None, agent_id: str) -> bool:
    """The live feed carries every conversation's traffic — customers' names,
    numbers and messages — so a socket opens only for a signed-in agent: a
    valid ACCESS token whose subject is the agent in the path, and who still
    exists (a removed agent's token stops working here as it does on the API).
    Browsers can't set headers on a WebSocket, hence the `token` query param."""
    if not token:
        return False
    from app.core.security import decode_token
    try:
        payload = decode_token(token)
    except Exception:
        return False
    if payload.get("type") != "access" or str(payload.get("sub")) != agent_id:
        return False
    import uuid
    try:
        uuid.UUID(agent_id)
    except ValueError:
        return False
    from sqlalchemy import select
    from app.database import AsyncSessionLocal
    from app.models.agent import Agent
    async with AsyncSessionLocal() as db:
        found = (await db.execute(select(Agent.id).where(Agent.id == agent_id))).first()
    return found is not None


@router.websocket("/ws/{agent_id}")
async def websocket_endpoint(websocket: WebSocket, agent_id: str):
    if not await _authorised(websocket.query_params.get("token"), agent_id):
        # Closing before accept() refuses the upgrade (HTTP 403).
        await websocket.close(code=WS_UNAUTHORIZED)
        return
    await websocket.accept()
    redis: aioredis.Redis = websocket.app.state.redis
    pubsub = redis.pubsub()

    async def listen_redis():
        while True:
            # PubSub.listen() uses the Redis client's command timeout. A timed
            # read returns None when idle, leaving the subscription open.
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=30.0)
            if msg is None or msg["type"] != "pmessage":
                continue
            frame = msg["data"]
            # A signing failure must not stop live delivery.
            try:
                frame = sign_ws_text(frame)
            except Exception as exc:
                _log.warning("ws media signing failed — frame relayed unsigned: %s", exc)
            # A ring skips the sockets of whoever is already on a call.
            if frame_is_for(frame if isinstance(frame, str) else frame.decode("utf-8", "replace"),
                            agent_id):
                await websocket.send_text(frame)

    async def listen_client():
        while True:
            data = await websocket.receive_text()
            event = json.loads(data)
            if event.get("type") == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))

    tasks = []
    try:
        await pubsub.psubscribe("ws:channel:*")
        tasks = [asyncio.create_task(listen_redis()), asyncio.create_task(listen_client())]
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    except WebSocketDisconnect:
        pass
    except RedisError as exc:
        # Both the browser and the phones reconnect after a socket closes.
        _log.warning("ws Redis feed failed: %s", exc)
        await websocket.close(code=1011)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await pubsub.aclose()
