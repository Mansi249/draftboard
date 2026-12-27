"""One short-lived publisher per write and one subscription per open viewer."""

import asyncio
import json
import logging
from contextlib import suppress
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError
from sqlalchemy import Uuid, column, select, values
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

import auth
import database
from auth import session_id, COOKIE, ORIGINS
from access import accessible
from sqlalchemy.exc import SQLAlchemyError
from config import settings
from models import Document, User

router = APIRouter()
CREATED = "annotation.created"
DELETED = "annotation.deleted"
UPDATED = "annotation.updated"
VERSION = "version.ready"


def channel(document_id: UUID) -> str:
    # Redis Pub/Sub channels span logical databases. Include the actual PostgreSQL DB.
    return f"review:{database.engine.url.database}:{document_id}"


def redis_client() -> Redis:
    return Redis(
        host=settings.redis_host, port=settings.redis_port,
        password=settings.redis_password.get_secret_value(), decode_responses=True,
        socket_connect_timeout=2, socket_timeout=3, retry=Retry(NoBackoff(), 0),
        protocol=2,
    )


async def publish(document_id: UUID, event: str, page: int | None = None):
    """Best effort after commit. A missed hint is repaired by the next REST snapshot."""
    try:
        async with asyncio.timeout(2), redis_client() as client:
            if event == VERSION:
                await client.publish(channel(document_id) + ":versions", VERSION)
            else:
                await client.publish(channel(document_id), json.dumps({"type": event, "page": page}))
    except (RedisError, OSError):
        logging.getLogger(__name__).warning("Live notification unavailable for %s", document_id)


def ready_version(document_id: UUID, token: str | None):
    """Read session, access and page bounds without holding a database connection for the socket lifetime."""
    uid = session_id(token)
    if not uid:
        return None
    with Session(database.engine) as session:
        query = accessible(uid, Document.page_count, Document.series_id)
        version = session.execute(query.where(Document.id == document_id)).one_or_none()
        if version:
            pages, series_id, role = version
            return pages, series_id, uid, role


def revalidate(checks):
    """Batch session and permission reads without combining grants from different viewers."""
    valid = set()
    # Bound SQL parameters and Redis command size even on a busy instance.
    for start in range(0, len(checks), 256):
        batch = checks[start:start + 256]
        identities = auth.sessions.mget([key for key, _, _ in batch])
        pairs = {(doc, initial[2]) for (_, doc, initial), identity in zip(batch, identities)
                 if identity == str(initial[2])}
        if not pairs:
            continue
        viewers = values(column("doc", Uuid), column("uid", Uuid), name="viewers").data(list(pairs))
        query = accessible(None, Document.id, Document.page_count,
                           Document.series_id, viewers.c.uid, viewers=viewers)
        with Session(database.engine) as db:
            rows = set(db.execute(query))
        # A second tab may have a different, already expired session for the same pair.
        valid.update(check for check, identity in zip(batch, identities)
                     if identity == str(check[2][2]) and (check[1], *check[2]) in rows)
    return valid


# One pending batch per event loop. Detach it before I/O so a newly joined
# socket never inherits a check that started before its handshake.
_pending = {}


def discard_cancelled(task):
    if task.cancelled():
        _pending.pop(task.get_loop(), None)


async def flush_checks(loop):
    await asyncio.sleep(1)
    waiting = _pending.pop(loop)
    checks = list({check for future, check in waiting.items() if not future.cancelled()})
    if not checks:
        return
    try:
        allowed = await run_in_threadpool(revalidate, checks)
    except Exception as exc:
        for future in waiting:
            if not future.done():
                future.set_exception(exc)
        return
    for future, check in waiting.items():
        if not future.done():
            future.set_result(check in allowed)


async def monitor(socket: WebSocket, document_id: UUID, initial):
    """Recheck even idle sockets. Missed Pub/Sub events cannot prolong access."""
    loop = asyncio.get_running_loop()
    check = (auth.key("session", socket.cookies[COOKIE]), document_id, initial)
    while True:
        if loop not in _pending:
            _pending[loop] = {}
            loop.create_task(flush_checks(loop)).add_done_callback(discard_cancelled)
        future = loop.create_future()
        _pending[loop][future] = check
        if not await future:
            await socket.close(code=4403)
            return


def member_names(ids):
    with Session(database.engine) as db:
        return {str(uid): name for uid, name in db.execute(
            select(User.id, User.name).where(User.id.in_([UUID(x) for x in set(ids)]))
        )}


HEARTBEAT = 10
PRESENCE_TTL = 30


class ClientMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Join(ClientMessage):
    type: Literal["join"]


class Cursor(ClientMessage):
    type: Literal["cursor"]
    page: int = Field(default=1, ge=1)
    x: float = Field(ge=0, le=1, allow_inf_nan=False)
    y: float = Field(ge=0, le=1, allow_inf_nan=False)


class Signal(ClientMessage):
    type: Literal["heartbeat", "cursor.hide"]


incoming = TypeAdapter(Join | Cursor | Signal)


async def renew(client: Redis, topic: str, connection: str, reviewer: str):
    """Expire individual connections so closing one tab leaves the user's other tabs online."""
    # Redis 7.4 field TTLs keep tabs independent. HSET resets a field's TTL.
    key = topic + ":presence"
    async with client.pipeline() as pipe:
        pipe.hset(key, connection, reviewer)
        pipe.hexpire(key, PRESENCE_TTL, connection)
        added, _ = await pipe.execute()
    if added:
        await client.publish(topic, "presence")


async def receive(socket: WebSocket, client: Redis, topic: str, connection: str, pages: int, uid: UUID):
    """Validate client signals and attach the identity established during the handshake."""
    clock = asyncio.get_running_loop().time
    deadline = clock() + HEARTBEAT
    reviewer = None
    last_beat = last_move = 0
    visible = False
    while True:
        async with asyncio.timeout_at(deadline):
            frame = await socket.receive()
        if frame["type"] == "websocket.disconnect":
            return
        raw = frame.get("text")
        if not raw or len(raw) > 512:
            raise ValueError
        message = incoming.validate_json(raw)
        if isinstance(message, Join):
            if reviewer is not None:
                raise ValueError
            reviewer = str(uid)
        elif reviewer is None:
            raise ValueError

        if message.type in ("join", "heartbeat"):
            if message.type == "heartbeat" and clock() - last_beat < HEARTBEAT / 2:
                continue
            last_beat = clock()
            await renew(client, topic, connection, reviewer)
            deadline = clock() + PRESENCE_TTL
        else:
            if message.type == "cursor":
                if message.page > pages:
                    raise ValueError
                if clock() - last_move < 0.05:
                    continue
                last_move = clock()
                visible = True
            elif not visible:
                continue
            else:
                visible = False
            await client.publish(topic, json.dumps({**message.model_dump(), "connection": connection}))


async def forward(socket: WebSocket, client: Redis, topic: str, document_id: UUID, connection: str, series_id: UUID):
    clock = asyncio.get_running_loop().time
    async with client.pubsub() as subscription:
        topics = [topic, channel(series_id) + ":versions"]
        # Wait for both subscriptions before signalling readiness. The client's subsequent snapshot
        # covers writes committed before Redis began forwarding events.
        await subscription.subscribe(*topics)
        for expected in topics:
            ack = await subscription.get_message(timeout=3)
            if not ack or ack["type"] != "subscribe" or ack["channel"] != expected:
                raise TimeoutError
        doc = str(document_id)
        await socket.send_json({"type": "ready", "document_id": doc})
        next_beat = clock() + HEARTBEAT
        names = {}
        while True:
            # A busy channel must not postpone heartbeats or expiry checks.
            if clock() >= next_beat:
                event = {"type": "heartbeat"}
                next_beat = clock() + HEARTBEAT
            else:
                message = await subscription.get_message(timeout=max(0, next_beat - clock()))
                if not message or message["type"] != "message":
                    continue
                data = message["data"]
                if data in (CREATED, DELETED, VERSION, "presence"):
                    event = {"type": data}
                else:
                    event = json.loads(data)
                    if event.get("connection") == connection:
                        continue
            if event["type"] in ("presence", "heartbeat"):
                event["members"] = await client.hgetall(topic + ":presence")
                ids = set(event["members"].values())
                if names.keys() != ids:
                    names = await run_in_threadpool(member_names, ids) if ids else {}
                event["names"] = names
            await socket.send_json({**event, "document_id": doc})


@router.websocket("/documents/{document_id}/live")
async def live(socket: WebSocket, document_id: UUID):
    if socket.headers.get("origin") not in ORIGINS:
        await socket.close(code=1008)
        return
    try:
        version = await run_in_threadpool(ready_version, document_id, socket.cookies.get(COOKIE))
    except (RedisError, SQLAlchemyError, OSError):
        await socket.close(code=1013)
        return
    if not version:
        await socket.close(code=1008)
        return
    pages, series_id, uid, _ = version
    await socket.accept()
    topic = channel(document_id)
    connection = str(uuid4())
    async with redis_client() as client:
        tasks = [
            asyncio.create_task(monitor(socket, document_id, version)),
            asyncio.create_task(receive(socket, client, topic, connection, pages, uid)),
            asyncio.create_task(forward(socket, client, topic, document_id, connection, series_id)),
        ]
        try:
            # A stopped reader, writer or access monitor ends the whole connection. Cancel its siblings
            # so no orphan task keeps polling PostgreSQL or holding a Redis subscription.
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except WebSocketDisconnect:
            pass
        except ValueError:
            await socket.close(code=1008)
        except (RedisError, OSError, SQLAlchemyError):
            await socket.close(code=1013)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # If Redis is unreachable, field expiry handles this connection.
            with suppress(RedisError, OSError):
                async with asyncio.timeout(2):
                    if await client.hdel(topic + ":presence", connection):
                        await client.publish(topic, "presence")
