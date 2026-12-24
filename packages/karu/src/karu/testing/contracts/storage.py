"""Reusable backend-agnostic contract test suite for Karu storage disks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import suppress

from karu.storage.contracts import Disk, FileNotFoundOnDiskError
from karu.testing.contracts._helpers import require_capability

__all__ = ["contract_disk_operations"]


async def _chunk_gen(parts: list[bytes]) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def contract_disk_operations(disk: Disk, *, prefix: str = "") -> None:
    """Exercise full ``Disk`` contract: CRUD, streaming, metadata, listing, and errors."""
    base = prefix.strip("/")

    def _key(name: str) -> str:
        return f"{base}/{name}" if base else name

    k_txt = _key("docs/hello.txt")
    k_str = _key("docs/note.md")
    k_stream = _key("bin/stream.bin")
    k_copy = _key("docs/hello-copy.txt")
    k_moved = _key("archive/hello-moved.txt")
    k_missing = _key("missing/nope.txt")

    created = [k_txt, k_str, k_stream, k_copy, k_moved]
    try:
        # Missing object checks
        require_capability(not await disk.exists(k_missing), "missing file reported as existing")
        try:
            await disk.get(k_missing)
            raise AssertionError("get() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.stat(k_missing)
            raise AssertionError("stat() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            async for _ in disk.get_stream(k_missing):
                pass
            raise AssertionError("get_stream() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.get_range(k_missing, 0, 4)
            raise AssertionError("get_range() on missing file must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.copy(k_missing, k_copy)
            raise AssertionError("copy() on missing src must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass
        try:
            await disk.move(k_missing, k_moved)
            raise AssertionError("move() on missing src must raise FileNotFoundOnDiskError")
        except FileNotFoundOnDiskError:
            pass

        # Put/get bytes & str
        await disk.put(k_txt, b"hello storage", content_type="text/plain")
        await disk.put(k_str, "markdown body", content_type="text/markdown")
        require_capability(await disk.exists(k_txt), "put() file not reported by exists()")
        require_capability(await disk.get(k_txt) == b"hello storage", "get() bytes mismatch")
        require_capability(await disk.get(k_str) == b"markdown body", "get() str mismatch")
        require_capability(
            await disk.get_range(k_txt, 6, 13) == b"storage", "get_range() subrange mismatch"
        )
        require_capability(await disk.get_range(k_txt, 3, 3) == b"", "get_range() empty mismatch")
        require_capability(
            await disk.get_range(k_txt, 6, 99) == b"storage", "get_range() clamped-end mismatch"
        )
        require_capability(
            await disk.get_range(k_txt, 13, 20) == b"", "get_range() start>=size mismatch"
        )
        for bad_start, bad_end in ((-1, 2), (5, 2)):
            try:
                await disk.get_range(k_txt, bad_start, bad_end)
                raise AssertionError(f"get_range({bad_start}, {bad_end}) must raise ValueError")
            except ValueError:
                pass

        # Stat metadata
        meta = await disk.stat(k_txt)
        require_capability(meta.path == k_txt, f"stat().path mismatch: {meta.path!r} != {k_txt!r}")
        require_capability(meta.size == len(b"hello storage"), f"stat().size mismatch: {meta.size}")
        require_capability(
            meta.last_modified.tzinfo is not None, "stat().last_modified must be tz-aware"
        )
        require_capability(bool(meta.content_type), "stat().content_type must be non-empty")

        # Streaming write & read
        payload_parts = [b"chunk-1-", b"chunk-2-", b"chunk-3"]
        await disk.put_stream(
            k_stream,
            _chunk_gen(payload_parts),
            content_type="application/octet-stream",
        )
        streamed = bytearray()
        async for piece in disk.get_stream(k_stream, chunk_size=5):
            streamed.extend(piece)
        require_capability(bytes(streamed) == b"".join(payload_parts), "stream round-trip mismatch")

        for start, end, expected in (
            (8, None, b"chunk-2-chunk-3"),
            (6, 10, b"1-ch"),
            (16, 99, b"chunk-3"),
            (4, 4, b""),
            (23, None, b""),
        ):
            part = b"".join(
                [p async for p in disk.get_stream(k_stream, start=start, end=end, chunk_size=5)]
            )
            require_capability(
                part == expected, f"get_stream(start={start}, end={end}) mismatch: {part!r}"
            )

        k_empty = _key("bin/empty.bin")
        created.append(k_empty)
        await disk.put(k_empty, b"")
        require_capability(await disk.get(k_empty) == b"", "empty file mismatch")
        require_capability(
            [p async for p in disk.get_stream(k_empty)] == [], "stream of an empty file mismatch"
        )

        # A key below an existing file is a missing key
        below = f"{k_txt}/nested.txt"
        require_capability(not await disk.exists(below), "exists() below a file must be False")
        require_capability(await disk.list(f"{below}/") == [], "list() below a file must be empty")
        await disk.delete(below)

        # List with prefix
        docs_prefix = _key("docs/")
        listed = await disk.list(docs_prefix)
        require_capability(
            k_txt in listed and k_str in listed,
            f"list({docs_prefix!r}) missing keys: {listed}",
        )
        require_capability(
            k_stream not in listed, f"list({docs_prefix!r}) leaked unrelated key: {listed}"
        )

        # Copy & move
        await disk.copy(k_txt, k_copy)
        require_capability(await disk.get(k_copy) == b"hello storage", "copy() content mismatch")
        require_capability(await disk.exists(k_txt), "copy() removed source file")

        await disk.move(k_copy, k_moved)
        require_capability(await disk.get(k_moved) == b"hello storage", "move() content mismatch")
        require_capability(not await disk.exists(k_copy), "move() left source file behind")

        # Delete & idempotent missing delete
        await disk.delete(k_moved)
        require_capability(not await disk.exists(k_moved), "delete() did not remove file")
        await disk.delete(k_moved)
        await disk.delete(k_missing)

        # A folder name can be a key once the files below it are gone
        k_folder = _key("archive")
        require_capability(await disk.list(k_folder) == [], "list() reports an emptied folder")
        created.append(k_folder)
        await disk.put(k_folder, b"file")
        require_capability(await disk.get(k_folder) == b"file", "put() on an emptied folder")
    finally:
        for key in created:
            with suppress(Exception):
                await disk.delete(key)
