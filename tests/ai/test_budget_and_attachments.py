"""Tests for ``karu.ai.budget`` (``TokenBudget``) and ``karu.ai.attachments``."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import BinaryContent, ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage

from karu import App, Options, ai
from karu.ai._support import AIError
from karu.ai.attachments import (
    DEFAULT_MAX_ATTACHMENT_BYTES,
    DEFAULT_MAX_TEXT_CHARS,
    _sniff_media_type,
    storage_attachment,
)
from karu.ai.budget import AIUsageRecorded, TokenBudget, TokenBudgetExceededError
from karu.config.env import read_testing_env
from karu.storage import Metadata, PathTraversalError
from karu.testing import StorageFake, TestClient


def _app(**options: Any) -> App:
    return App(Options(env=read_testing_env(), **options))


def _fixed_usage_model(
    *,
    input_tokens: int = 10,
    output_tokens: int = 5,
    text: str = "ok",
    calls: list[int] | None = None,
) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        if calls is not None:
            calls.append(1)
        return ModelResponse(
            parts=[TextPart(text)],
            usage=RequestUsage(input_tokens=input_tokens, output_tokens=output_tokens),
            model_name="fixed-test-model",
        )

    return FunctionModel(respond)


# ---------------------------------------------------------------------------
# TokenBudget
# ---------------------------------------------------------------------------


def test_token_budget_validates_init_arguments() -> None:
    with pytest.raises(ValueError, match="limit"):
        TokenBudget(limit=0, scope="tenant:1")
    with pytest.raises(ValueError, match="limit"):
        TokenBudget(limit=True, scope="tenant:1")
    with pytest.raises(ValueError, match="reserve"):
        TokenBudget(limit=100, reserve=-1, scope="tenant:1")
    with pytest.raises(ValueError, match="window"):
        TokenBudget(limit=100, window=timedelta(0), scope="tenant:1")
    with pytest.raises(ValueError, match="prefix"):
        TokenBudget(limit=100, scope="tenant:1", prefix="   ")


async def test_token_budget_empty_scope_fails_closed() -> None:
    with pytest.raises(AIError, match="scope"):
        TokenBudget(limit=100, scope="")
    with pytest.raises(AIError, match="scope"):
        TokenBudget(limit=100, scope="   ")

    calls: list[int] = []
    budget = TokenBudget(limit=100, scope=lambda: "   ")
    agent = Agent(
        name="support",
        capabilities=[ai.Karu(), budget],
    )
    async with (
        TestClient(_app(ai_model=_fixed_usage_model(calls=calls))) as client,
        client.scope(),
    ):
        with pytest.raises(AIError, match="scope"):
            await agent.run("hello")
    assert calls == []


async def test_token_budget_enforces_limit_and_emits_usage_event() -> None:
    calls: list[int] = []
    model = _fixed_usage_model(input_tokens=40, output_tokens=20, calls=calls)
    agent = Agent(
        name="billing-bot",
        capabilities=[ai.Karu(), TokenBudget(limit=100, scope="tenant:acme")],
    )

    async with TestClient(_app(ai_model=model)) as client:
        with client.fake_events() as events:
            async with client.scope():
                first = await agent.run("first")
                assert first.output == "ok"
                second = await agent.run("second")
                assert second.output == "ok"
                # Total used is now 120 >= 100; third call must fail BEFORE reaching the model.
                with pytest.raises(TokenBudgetExceededError) as exc_info:
                    await agent.run("third")

            err = exc_info.value
            assert err.status_code == 429
            assert err.scope == "tenant:acme"
            assert err.limit == 100
            assert err.used == 120
            assert len(calls) == 2

            recorded = events.dispatched(AIUsageRecorded)
            assert len(recorded) == 2
            ev = recorded[0]
            assert ev.agent == "billing-bot"
            assert ev.model == "function:respond:"
            assert ev.scope == "tenant:acme"
            assert ev.input_tokens == 40
            assert ev.output_tokens == 20
            assert ev.total_tokens == 60
            assert ev.recorded_at is not None


async def test_token_budget_atomic_prereservation_blocks_concurrent_race() -> None:
    started = asyncio.Event()
    release = asyncio.Event()
    calls: list[int] = []

    async def slow_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        calls.append(1)
        started.set()
        await release.wait()
        return ModelResponse(
            parts=[TextPart("done")],
            usage=RequestUsage(input_tokens=25, output_tokens=15),
            model_name="slow-model",
        )

    agent = Agent(
        name="concurrent-bot",
        capabilities=[
            ai.Karu(),
            TokenBudget(limit=100, reserve=60, scope="tenant:race"),
        ],
    )

    async with TestClient(_app(ai_model=FunctionModel(slow_model))) as client:

        async def run_once() -> str:
            async with client.scope():
                return (await agent.run("go")).output

        task1 = asyncio.create_task(run_once())
        await started.wait()

        # 60 tokens are already reserved by task1, so a second concurrent run needing 60
        # must fail immediately before calling the model (60 + 60 > 100).
        with pytest.raises(TokenBudgetExceededError) as exc_info:
            await run_once()
        assert exc_info.value.used == 60
        assert exc_info.value.limit == 100
        assert len(calls) == 1

        # Let task1 finish: actual usage is 40, so the unused 20 reserved tokens are returned.
        release.set()
        assert await task1 == "done"

        # Now only 40 tokens are used, so another run reserving 60 (40 + 60 <= 100) succeeds!
        assert await run_once() == "done"
        assert len(calls) == 2


async def test_token_budget_releases_reservation_on_error_and_cancellation() -> None:
    should_fail = True
    started = asyncio.Event()
    block = asyncio.Event()

    async def flaky_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        if should_fail:
            raise RuntimeError("provider exploded")
        started.set()
        await block.wait()
        return ModelResponse(
            parts=[TextPart("ok")],
            usage=RequestUsage(input_tokens=10, output_tokens=5),
            model_name="flaky",
        )

    agent = Agent(
        name="flaky-bot",
        capabilities=[
            ai.Karu(),
            TokenBudget(limit=50, reserve=50, scope="tenant:reconcile"),
        ],
    )

    async with TestClient(_app(ai_model=FunctionModel(flaky_model))) as client:
        # 1. Provider raises an exception: full reservation of 50 must be released.
        async with client.scope():
            with pytest.raises(RuntimeError, match="provider exploded"):
                await agent.run("boom")

        # 2. Task is cancelled mid-flight: full reservation of 50 must also be released.
        should_fail = False

        async def run_and_wait() -> Any:
            async with client.scope():
                return await agent.run("cancel me")

        task = asyncio.create_task(run_and_wait())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        # 3. Because both failed/cancelled runs released their 50-token reservation,
        # a subsequent run reserving 50 still fits within limit=50!
        block.set()
        async with client.scope():
            res = await agent.run("succeeds")
        assert res.output == "ok"


async def test_token_budget_window_resets_with_client_travel() -> None:
    agent = Agent(
        name="window-bot",
        capabilities=[
            ai.Karu(),
            TokenBudget(limit=50, window=timedelta(hours=1), scope="tenant:clock"),
        ],
    )

    async with TestClient(
        _app(ai_model=_fixed_usage_model(input_tokens=30, output_tokens=20))
    ) as client:
        with client.fake_events() as events:
            async with client.scope():
                await agent.run("first")
                with pytest.raises(TokenBudgetExceededError):
                    await agent.run("second")

            client.travel(timedelta(hours=1, seconds=1))

            async with client.scope():
                res = await agent.run("after travel")
                assert res.output == "ok"

            recorded = events.dispatched(AIUsageRecorded)
            assert len(recorded) == 2
            assert recorded[1].recorded_at - recorded[0].recorded_at >= timedelta(hours=1)


async def test_token_budget_isolates_multiple_tenants() -> None:
    active_tenant = "tenant:alpha"
    agent = Agent(
        name="multi-tenant",
        capabilities=[
            ai.Karu(),
            TokenBudget(limit=30, scope=lambda: active_tenant),
        ],
    )

    async with (
        TestClient(_app(ai_model=_fixed_usage_model(input_tokens=20, output_tokens=15))) as client,
        client.scope(),
    ):
        await agent.run("alpha-1")
        with pytest.raises(TokenBudgetExceededError) as exc_info:
            await agent.run("alpha-2")
        assert exc_info.value.scope == "tenant:alpha"

        active_tenant = "tenant:beta"
        res = await agent.run("beta-1")
        assert res.output == "ok"


# ---------------------------------------------------------------------------
# storage_attachment & magic-byte sniffing
# ---------------------------------------------------------------------------


_PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
_PDF_BYTES = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
_JPEG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00" * 16
_GIF_BYTES = b"GIF89a" + b"\x00" * 16
_WEBP_BYTES = b"RIFF\x24\x00\x00\x00WEBP" + b"\x00" * 16
_WAV_BYTES = b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 16
_MP3_BYTES = b"ID3\x03\x00" + b"\x00" * 16
_OGG_BYTES = b"OggS\x00\x02" + b"\x00" * 16
_FLAC_BYTES = b"fLaC\x00\x00" + b"\x00" * 16
_MP4_BYTES = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 16
_M4A_BYTES = b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 16


@pytest.mark.parametrize(
    ("header", "path", "expected"),
    [
        (_PNG_BYTES, "spoofed.txt", "image/png"),
        (_PDF_BYTES, "spoofed.txt", "application/pdf"),
        (_JPEG_BYTES, "photo.bin", "image/jpeg"),
        (_GIF_BYTES, "anim.bin", "image/gif"),
        (_WEBP_BYTES, "pic.bin", "image/webp"),
        (_WAV_BYTES, "sound.bin", "audio/wav"),
        (_MP3_BYTES, "track.bin", "audio/mpeg"),
        (_OGG_BYTES, "voice.bin", "audio/ogg"),
        (_FLAC_BYTES, "lossless.bin", "audio/flac"),
        (_MP4_BYTES, "clip.bin", "video/mp4"),
        (_M4A_BYTES, "memo.bin", "audio/mp4"),
        (b"hello world", "notes.txt", "text/plain"),
        (b"# heading\n", "readme.md", "text/markdown"),
        (b"a,b\n1,2\n", "data.csv", "text/csv"),
        (b'{"a": 1}', "config.json", "application/json"),
        (b"<root><item/></root>", "data.xml", "application/xml"),
        (b"key: value\n", "config.yaml", "application/yaml"),
        (b"<html><body>hi</body></html>", "sneaky.txt", "text/html"),
        (b"  <!DOCTYPE html><html></html>", "page.txt", "text/html"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"></svg>', "icon.txt", "image/svg+xml"),
        (b'<?xml version="1.0"?><svg></svg>', "icon.xml", "image/svg+xml"),
        (b"plain text", "page.html", "text/html"),
        (b"plain text", "vector.svg", "image/svg+xml"),
        (b"\x7fELF\x02\x01\x01\x00", "binary.txt", "application/octet-stream"),
    ],
)
def test_sniff_media_type(header: bytes, path: str, expected: str) -> None:
    assert _sniff_media_type(header, path) == expected


async def test_storage_attachment_disk_allowlist_and_path_traversal() -> None:
    async with TestClient(_app(ai_model=TestModel())) as client:
        with client.fake_disk("uploads") as disk:
            await disk.put("docs/hello.txt", b"hello")

            async with client.scope():
                with pytest.raises(AIError, match="allowed_disks"):
                    await storage_attachment("uploads", "docs/hello.txt", allowed_disks=[])

                with pytest.raises(AIError, match="allowed_disks"):
                    await storage_attachment(
                        "uploads",
                        "docs/hello.txt",
                        allowed_disks="uploads",  # type: ignore[arg-type]
                    )

                with pytest.raises(AIError, match="not allowed"):
                    await storage_attachment("private", "docs/hello.txt", allowed_disks=["uploads"])

                bad_paths = (
                    "../secret.txt",
                    "/etc/passwd",
                    "docs/../secret.txt",
                    "a\x00b.txt",
                )
                for bad_path in bad_paths:
                    with pytest.raises(PathTraversalError):
                        await storage_attachment("uploads", bad_path, allowed_disks=["uploads"])


async def test_storage_attachment_owner_check_sync_and_async() -> None:
    async with TestClient(_app(ai_model=TestModel())) as client:
        with client.fake_disk("uploads") as disk:
            await disk.put("users/1/note.txt", b"private note")

            async with client.scope():
                with pytest.raises(AIError, match="Access denied"):
                    await storage_attachment(
                        "uploads",
                        "users/1/note.txt",
                        allowed_disks=["uploads"],
                        owner_check=lambda d, p: False,
                    )

                async def async_deny(d: str, p: str) -> bool:
                    return d == "uploads" and p.startswith("users/2/")

                with pytest.raises(AIError, match="Access denied"):
                    await storage_attachment(
                        "uploads",
                        "users/1/note.txt",
                        allowed_disks=["uploads"],
                        owner_check=async_deny,
                    )

                async def async_allow(d: str, p: str) -> bool:
                    return d == "uploads" and p.startswith("users/1/")

                content = await storage_attachment(
                    "uploads",
                    "users/1/note.txt",
                    allowed_disks=["uploads"],
                    owner_check=async_allow,
                )
                assert isinstance(content, BinaryContent)
                assert content.media_type == "text/plain"
                assert content.data == b"private note"


async def test_storage_attachment_enforces_max_bytes_stat_and_streaming() -> None:
    class _LyingStatDisk(StorageFake):
        """Reports a small size in ``stat()`` while streaming more bytes than allowed."""

        def __init__(self) -> None:
            super().__init__(name="uploads")
            self.stream_calls = 0

        async def stat(self, path: str) -> Metadata:
            real = await super().stat(path)
            if path == "lying.txt":
                return Metadata(
                    path=real.path,
                    size=4,
                    last_modified=real.last_modified,
                    content_type=real.content_type,
                    etag=real.etag,
                )
            return real

        def get_stream(
            self,
            path: str,
            *,
            start: int = 0,
            end: int | None = None,
            chunk_size: int = 65536,
        ) -> AsyncIterator[bytes]:
            self.stream_calls += 1
            return super().get_stream(path, start=start, end=end, chunk_size=chunk_size)

    lying_disk = _LyingStatDisk()
    app = _app(ai_model=TestModel())
    app.storage.register("uploads", lying_disk)

    async with TestClient(app) as client:
        await lying_disk.put("big.txt", b"x" * 100)
        await lying_disk.put("lying.txt", b"y" * 100)

        async with client.scope():
            # 1. Caught by stat() pre-check BEFORE get_stream() is ever called.
            with pytest.raises(AIError, match="max_bytes"):
                await storage_attachment(
                    "uploads", "big.txt", allowed_disks=["uploads"], max_bytes=10
                )
            assert lying_disk.stream_calls == 0

            # 2. stat() lies (says 4 bytes), but get_stream() yields 100 bytes -> rejected!
            with pytest.raises(AIError, match="max_bytes"):
                await storage_attachment(
                    "uploads", "lying.txt", allowed_disks=["uploads"], max_bytes=10
                )
            assert lying_disk.stream_calls == 1


async def test_storage_attachment_sniffs_magic_bytes_blocks_html_svg_and_caps_text() -> None:
    assert DEFAULT_MAX_ATTACHMENT_BYTES == 10 * 1024 * 1024
    assert DEFAULT_MAX_TEXT_CHARS == 32_000

    async with TestClient(_app(ai_model=TestModel())) as client:
        with client.fake_disk("uploads") as disk:
            await disk.put("spoofed_png.txt", _PNG_BYTES, content_type="text/plain")
            await disk.put("spoofed_pdf.txt", _PDF_BYTES, content_type="text/plain")
            await disk.put("evil.txt", b"<html><script>alert(1)</script></html>")
            await disk.put("vector.txt", b'<svg xmlns="http://www.w3.org/2000/svg"></svg>')
            await disk.put("long.txt", ("a" * 50).encode("utf-8"))

            async with client.scope():
                # Magic bytes override spoofed .txt extension and text/plain Content-Type.
                png = await storage_attachment(
                    "uploads", "spoofed_png.txt", allowed_disks=["uploads"]
                )
                assert png.media_type == "image/png"
                assert png.data == _PNG_BYTES

                pdf = await storage_attachment(
                    "uploads", "spoofed_pdf.txt", allowed_disks=["uploads"]
                )
                assert pdf.media_type == "application/pdf"
                assert pdf.data == _PDF_BYTES

                # Explicit allowed_media_types rejects non-matching sniffed type.
                with pytest.raises(AIError, match="not allowed"):
                    await storage_attachment(
                        "uploads",
                        "spoofed_pdf.txt",
                        allowed_disks=["uploads"],
                        allowed_media_types=["image/png"],
                    )

                # HTML and SVG are rejected by default even with a .txt extension.
                with pytest.raises(AIError, match="not allowed"):
                    await storage_attachment("uploads", "evil.txt", allowed_disks=["uploads"])
                with pytest.raises(AIError, match="not allowed"):
                    await storage_attachment("uploads", "vector.txt", allowed_disks=["uploads"])

                # Caller can explicitly opt into HTML/SVG via allowed_media_types.
                html = await storage_attachment(
                    "uploads",
                    "evil.txt",
                    allowed_disks=["uploads"],
                    allowed_media_types=["text/html"],
                )
                assert html.media_type == "text/html"

                # Textual character cap enforced on UTF-8 text attachments.
                with pytest.raises(AIError, match="max_text_chars"):
                    await storage_attachment(
                        "uploads",
                        "long.txt",
                        allowed_disks=["uploads"],
                        max_text_chars=20,
                    )
                ok_text = await storage_attachment(
                    "uploads",
                    "long.txt",
                    allowed_disks=["uploads"],
                    max_text_chars=50,
                )
                assert ok_text.media_type == "text/plain"
                assert len(ok_text.data) == 50
