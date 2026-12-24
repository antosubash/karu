"""Contract tests exercising cache, session, and queue drivers against karu.testing.contracts."""

from __future__ import annotations

import base64
import email
import email.policy
import importlib.util
import json
import logging
import uuid
from email.utils import parseaddr
from pathlib import Path
from typing import Any

import pytest

from karu._internal.json import SecretStr
from karu.cache.database import DatabaseStore, create_cache_tables
from karu.cache.file_store import FileStore
from karu.cache.stores_extra import FailoverStore
from karu.cache.stores_local import MemoryStore
from karu.config import DatabaseConfig, HashingConfig
from karu.db import DB, open_db
from karu.hash.hasher import Hasher
from karu.mail.message import Address, Attachment, Message
from karu.mail.ses import SESTransport
from karu.mail.transports import LogTransport, MemoryTransport, ResendTransport
from karu.queue.database import DatabaseDriver, create_queue_tables
from karu.queue.drivers_local import MemoryDriver
from karu.schema.runner import Schema
from karu.session.database import DatabaseSessionStore, create_sessions_table
from karu.session.stores import FileSessionStore, MemorySessionStore
from karu.testing import HttpFake, require_redis
from karu.testing.contracts import (
    contract_cache_lock,
    contract_cache_store,
    contract_hasher,
    contract_mail_transport,
    contract_queue_driver,
    contract_session_store,
)


def _open_sqlite(tmp_path: Path, name: str) -> DB:
    return open_db(DatabaseConfig(url=SecretStr(f"sqlite+aiosqlite:///{tmp_path / name}")))


# --- Cache store & lock contracts ---


async def test_cache_contract_memory() -> None:
    store = MemoryStore()
    await contract_cache_store(store)
    await contract_cache_lock(store)


async def test_cache_contract_file(tmp_path: Path) -> None:
    store = FileStore(tmp_path / "cache")
    await contract_cache_store(store)
    await contract_cache_lock(store)


class _FailingCacheStore:
    """Primary cache store that always raises OSError to exercise FailoverStore fallback."""

    def __getattr__(self, _name: str) -> Any:
        async def _boom(*_args: Any, **_kwargs: Any) -> Any:
            raise OSError("primary cache unavailable")

        return _boom


async def test_cache_contract_failover() -> None:
    healthy = FailoverStore(MemoryStore(), MemoryStore())
    await contract_cache_store(healthy)
    await contract_cache_lock(healthy)

    degraded = FailoverStore(_FailingCacheStore(), MemoryStore())
    await contract_cache_store(degraded)
    await contract_cache_lock(degraded)


async def test_cache_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "cache.db")
    try:
        await create_cache_tables(Schema(db))
        store = DatabaseStore(db)
        await contract_cache_store(store)
        await contract_cache_lock(store)
    finally:
        await db.close()


async def test_cache_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisCacheStore

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_contract_{uuid.uuid4().hex[:8]}:"
        store = RedisCacheStore(client, prefix=prefix)
        await contract_cache_store(store, prefix=f"{prefix}c:")
        await contract_cache_lock(store, prefix=f"{prefix}l:")
    finally:
        await client.aclose()


# --- Session store contracts ---


async def test_session_contract_memory() -> None:
    await contract_session_store(MemorySessionStore())


async def test_session_contract_file(tmp_path: Path) -> None:
    await contract_session_store(FileSessionStore(tmp_path / "sessions"))


async def test_session_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "sessions.db")
    try:
        await create_sessions_table(Schema(db))
        await contract_session_store(DatabaseSessionStore(db))
    finally:
        await db.close()


async def test_session_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.redis.stores import RedisSessionStore

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_sess_contract_{uuid.uuid4().hex[:8]}:"
        await contract_session_store(RedisSessionStore(client, prefix=prefix))
    finally:
        await client.aclose()


# --- Queue driver contracts ---


async def test_queue_contract_memory() -> None:
    await contract_queue_driver(MemoryDriver())


async def test_queue_contract_sqlite(tmp_path: Path) -> None:
    db = _open_sqlite(tmp_path, "queue.db")
    try:
        await create_queue_tables(Schema(db))
        await contract_queue_driver(DatabaseDriver(db))
    finally:
        await db.close()


async def test_queue_contract_redis() -> None:
    import redis.asyncio as aioredis

    from karu.queue.redis_driver import RedisDriver

    client = aioredis.from_url(require_redis())
    try:
        prefix = f"karu_q_contract_{uuid.uuid4().hex[:8]}:"
        await contract_queue_driver(RedisDriver(client, prefix=prefix))
    finally:
        await client.aclose()


# --- Mail transport contracts ---


async def test_mail_contract_memory() -> None:
    transport = MemoryTransport()
    await contract_mail_transport(transport, inspect_sent=lambda: transport.messages)


async def test_mail_contract_log(caplog: pytest.LogCaptureFixture) -> None:
    logger = logging.getLogger("karu.mail.contract_test")
    transport = LogTransport(logger=logger)
    with caplog.at_level(logging.INFO, logger="karu.mail.contract_test"):
        await contract_mail_transport(transport)
    assert any("Contract Plain" in rec.message for rec in caplog.records)
    assert any("Contract Rich" in rec.message for rec in caplog.records)


def _parse_address(raw: str) -> Address:
    name, addr = parseaddr(raw)
    return Address(addr, name)


async def test_mail_contract_resend() -> None:
    sent: list[Message] = []

    def handler(req: Any) -> Any:
        payload = json.loads(req.content.decode("utf-8"))
        attachments = tuple(
            Attachment(
                filename=att["filename"],
                content=base64.b64decode(att["content"]),
                content_type=att.get("content_type", "application/octet-stream"),
                content_id=att.get("content_id"),
            )
            for att in payload.get("attachments", ())
        )
        sent.append(
            Message(
                from_address=_parse_address(payload["from"]),
                to=tuple(_parse_address(a) for a in payload.get("to", ())),
                cc=tuple(_parse_address(a) for a in payload.get("cc", ())),
                bcc=tuple(_parse_address(a) for a in payload.get("bcc", ())),
                reply_to=_parse_address(payload["reply_to"]) if payload.get("reply_to") else None,
                subject=payload["subject"],
                text=payload.get("text"),
                html=payload.get("html"),
                attachments=attachments,
                headers=dict(payload.get("headers") or {}),
            )
        )
        return HttpFake.response({"id": f"re_{len(sent)}"}, status=200)

    transport = ResendTransport(SecretStr("re_test_contract_key"))
    with HttpFake() as http:
        http.fake("https://api.resend.com/emails", handler)
        await contract_mail_transport(transport, inspect_sent=lambda: sent)


async def test_mail_contract_ses() -> None:
    sent: list[Message] = []

    def handler(req: Any) -> Any:
        payload = json.loads(req.content.decode("utf-8"))
        raw_bytes = base64.b64decode(payload["Content"]["Raw"]["Data"])
        mime = email.message_from_bytes(raw_bytes, policy=email.policy.default)
        dest = payload.get("Destination", {})
        text_body: str | None = None
        html_body: str | None = None
        attachments: list[Attachment] = []
        if mime.is_multipart():
            for part in mime.walk():
                if part.is_multipart():
                    continue
                disp = part.get_content_disposition()
                ctype = part.get_content_type()
                if disp == "attachment" or part.get_filename():
                    raw_part = part.get_payload(decode=True)
                    content_bytes = raw_part if isinstance(raw_part, bytes) else b""
                    attachments.append(
                        Attachment(
                            filename=part.get_filename() or "attachment",
                            content=content_bytes,
                            content_type=ctype,
                        )
                    )
                elif ctype == "text/plain" and text_body is None:
                    text_body = part.get_content()
                elif ctype == "text/html" and html_body is None:
                    html_body = part.get_content()
        else:
            text_body = mime.get_content()

        custom_headers = {k: str(v) for k, v in mime.items() if k.lower().startswith("x-")}
        reply_to_raw = mime.get("Reply-To")
        sent.append(
            Message(
                from_address=_parse_address(payload["FromEmailAddress"]),
                to=tuple(_parse_address(a) for a in dest.get("ToAddresses", ())),
                cc=tuple(_parse_address(a) for a in dest.get("CcAddresses", ())),
                bcc=tuple(_parse_address(a) for a in dest.get("BccAddresses", ())),
                reply_to=_parse_address(str(reply_to_raw)) if reply_to_raw else None,
                subject=str(mime.get("Subject", "")),
                text=text_body,
                html=html_body,
                attachments=tuple(attachments),
                headers=custom_headers,
            )
        )
        return HttpFake.response({"MessageId": f"ses_{len(sent)}"}, status=200)

    transport = SESTransport(
        region="us-east-1",
        access_key_id="AKIA_CONTRACT",
        secret_access_key="secret-contract-key",
    )
    with HttpFake() as http:
        http.fake("https://email.us-east-1.amazonaws.com/v2/email/outbound-emails", handler)
        await contract_mail_transport(transport, inspect_sent=lambda: sent)


# --- Password hasher contracts ---


async def test_hasher_contract_argon2id() -> None:
    hasher = Hasher(HashingConfig(driver="argon2id", time_cost=1, memory_cost=8192, parallelism=1))
    try:
        await contract_hasher(hasher)
    finally:
        hasher.close()


async def test_hasher_contract_bcrypt() -> None:
    if importlib.util.find_spec("bcrypt") is None:
        pytest.skip("optional bcrypt extra not installed")
    hasher = Hasher(HashingConfig(driver="bcrypt", bcrypt_rounds=4))
    try:
        await contract_hasher(hasher)
    finally:
        hasher.close()
