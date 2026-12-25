"""S3-compatible object storage disk powered by lazy-imported ``obstore``."""

from __future__ import annotations

import builtins
import contextlib
import warnings
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import quote

from karu._internal.json import SecretStr
from karu._internal.protocols import Clock
from karu.dates import now as date_now
from karu.storage._s3_helpers import (
    build_s3_store,
    extract_s3_content_type,
    is_missing_bucket,
    is_range_out_of_bounds,
    s3_errors,
    s3_not_found,
)
from karu.storage.contracts import (
    FileNotFoundOnDiskError,
    Metadata,
    SignedRequest,
    StorageError,
    guess_content_type,
    validate_byte_range,
)
from karu.storage.path_safety import (
    filter_listed_keys,
    normalize_prefix,
    normalize_storage_path,
)

__all__ = ["S3Config", "S3Disk"]

_STREAM_PART_BYTES = 4 * 1024 * 1024


def _import_obstore() -> Any:
    try:
        import obstore
    except ImportError as exc:
        raise ImportError(
            "S3Disk requires the optional 'storage' extra: pip install 'karu[storage]'."
        ) from exc
    return obstore


@dataclass(frozen=True, slots=True)
class S3Config:
    """Configuration for ``S3Disk`` (AWS S3, RustFS, R2, MinIO, etc.)."""

    bucket: str
    endpoint: str | None = None
    region: str = "us-east-1"
    access_key_id: str = ""
    secret_access_key: SecretStr = field(default_factory=lambda: SecretStr(""))
    session_token: SecretStr = field(default_factory=lambda: SecretStr(""))
    prefix: str = ""
    allow_http: bool = False
    connect_timeout: float = 10.0
    timeout: float = 30.0
    public: bool = False
    public_url: str = ""
    force_path_style: bool | None = None
    cache_control: str = ""

    def __post_init__(self) -> None:
        if self.endpoint and self.endpoint.lower().startswith("http://") and not self.allow_http:
            raise ValueError(
                f"The S3 endpoint {self.endpoint!r} is not encrypted: set S3_ALLOW_HTTP=true "
                "(allow_http=True) if that is meant, or use https://."
            )
        has_id = bool(self.access_key_id)
        has_secret = bool(self.secret_access_key.get_secret_value())
        if has_id != has_secret or (self.session_token.get_secret_value() and not has_id):
            raise ValueError(
                "S3 keys are incomplete: set both the access key ID and the secret access key, "
                "or neither to use the credentials of the environment."
            )


class S3Disk:
    """Async S3 disk backed by Rust ``obstore`` with lazy import for bare wheels."""

    def __init__(self, config: S3Config, *, clock: Clock | None = None) -> None:
        self._config = config
        self._clock = clock
        self._prefix = normalize_prefix(config.prefix) if config.prefix else ""
        self.public = config.public
        self._store: Any | None = None

    @property
    def config(self) -> S3Config:
        return self._config

    @property
    def cache_control(self) -> str:
        return self._config.cache_control

    def _attributes(self, content_type: str) -> dict[str, str]:
        attributes = {"Content-Type": content_type}
        if self._config.cache_control:  # sent by S3 and a CDN in front of it
            attributes["Cache-Control"] = self._config.cache_control
        return attributes

    def _ensure_store(self) -> tuple[Any, Any]:
        obstore = _import_obstore()
        if self._store is None:
            self._store = build_s3_store(obstore, self._config)
        return obstore, self._store

    def _full_key(self, path: str) -> tuple[str, str]:
        norm = normalize_storage_path(path)
        full = f"{self._prefix}/{norm}" if self._prefix else norm
        return norm, full

    def _strip_prefix(self, key: str) -> str:
        if not self._prefix:
            return key
        head = f"{self._prefix}/"
        return key[len(head) :] if key.startswith(head) else key

    def _now(self) -> Any:
        return self._clock.now() if self._clock is not None else date_now()

    async def get(self, path: str) -> bytes:
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        with s3_not_found(obstore, "get", norm):
            result = await obstore.get_async(store, full)
            return bytes(await result.bytes_async())

    async def get_range(self, path: str, start: int, end: int) -> bytes:
        validate_byte_range(start, end)
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        if end == start:
            await self.stat(norm)
            return b""
        with s3_not_found(obstore, "get_range", norm):
            try:
                return bytes(await obstore.get_range_async(store, full, start=start, end=end))
            except obstore.exceptions.BaseError as exc:
                if await self._starts_past_end(norm, start, exc):
                    return b""
                raise

    async def _starts_past_end(self, norm: str, start: int, exc: Exception) -> bool:
        """Whether a ranged read failed only because ``start`` is at or past the object's end."""
        if not is_range_out_of_bounds(exc):
            return False
        try:
            return start >= (await self.stat(norm)).size
        except FileNotFoundOnDiskError:
            raise
        except StorageError:
            return False

    async def get_stream(
        self,
        path: str,
        *,
        start: int = 0,
        end: int | None = None,
        chunk_size: int = 65536,
    ) -> AsyncIterator[bytes]:
        validate_byte_range(start, end)
        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive.")
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        if start == end:
            await self.stat(norm)
            return
        if start == 0 and end is None:
            with s3_not_found(obstore, "get_stream", norm):
                result = await obstore.get_async(store, full)
                async for chunk in result.stream(min_chunk_size=chunk_size):
                    if chunk:
                        yield bytes(chunk)
            return
        # A long range would run into the timeout when the reader is slow, so it is read in
        # parts. ``if_match`` makes it fail, not mix versions, if the object is replaced.
        options: dict[str, Any] = {}
        pos = start
        while end is None or pos < end:
            part_end = (
                pos + _STREAM_PART_BYTES if end is None else min(pos + _STREAM_PART_BYTES, end)
            )
            with s3_not_found(obstore, "get_stream", norm):
                try:
                    result = await obstore.get_async(
                        store, full, options={**options, "range": (pos, part_end)}
                    )
                    part = memoryview(await result.bytes_async())
                except obstore.exceptions.BaseError as exc:
                    if pos == start and await self._starts_past_end(norm, start, exc):
                        return
                    raise
            for offset in range(0, len(part), chunk_size):
                yield bytes(part[offset : offset + chunk_size])
            pos += len(part)
            size = int(result.meta["size"])
            end = size if end is None else min(end, size)
            if etag := result.meta.get("e_tag"):
                options["if_match"] = etag

    async def put(
        self,
        path: str,
        data: bytes | str,
        *,
        content_type: str | None = None,
    ) -> None:
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        payload = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        ct = content_type.strip() if content_type else guess_content_type(norm)
        with s3_errors(obstore, "put", norm):
            await obstore.put_async(store, full, payload, attributes=self._attributes(ct))

    async def put_stream(
        self,
        path: str,
        chunks: AsyncIterable[bytes],
        *,
        content_type: str | None = None,
    ) -> None:
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        ct = content_type.strip() if content_type else guess_content_type(norm)
        with s3_errors(obstore, "put_stream", norm):
            await obstore.put_async(store, full, chunks, attributes=self._attributes(ct))

    async def exists(self, path: str) -> bool:
        try:
            await self.stat(path)
        except FileNotFoundOnDiskError:
            return False
        return True

    async def delete(self, path: str) -> None:
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        with s3_errors(obstore, "delete", norm):
            try:
                await obstore.delete_async(store, full)
            except FileNotFoundError as exc:
                if is_missing_bucket(exc):
                    raise
                return

    async def copy(self, src: str, dst: str) -> None:
        obstore, store = self._ensure_store()
        src_norm, src_full = self._full_key(src)
        _, dst_full = self._full_key(dst)
        with s3_not_found(obstore, "copy", src_norm):
            await obstore.copy_async(store, src_full, dst_full, overwrite=True)

    async def move(self, src: str, dst: str) -> None:
        obstore, store = self._ensure_store()
        src_norm, src_full = self._full_key(src)
        dst_norm, dst_full = self._full_key(dst)
        with s3_not_found(obstore, "move", src_norm):
            await obstore.copy_async(store, src_full, dst_full, overwrite=True)
        if dst_norm != src_norm:
            with s3_errors(obstore, "move", src_norm), contextlib.suppress(FileNotFoundError):
                await obstore.delete_async(store, src_full)

    async def stat(self, path: str) -> Metadata:
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        with s3_not_found(obstore, "stat", norm):
            res = await obstore.get_async(store, full, options={"head": True})
        meta = res.meta
        return Metadata(
            path=norm,
            size=int(meta["size"]),
            last_modified=meta["last_modified"],
            content_type=extract_s3_content_type(res) or guess_content_type(norm),
            etag=meta.get("e_tag"),
        )

    async def _list_raw(self, obstore: Any, store: Any, prefix: str | None) -> builtins.list[str]:
        with s3_errors(obstore, "list", prefix or ""):
            keys = [
                self._strip_prefix(meta["path"])
                async for batch in obstore.list(store, prefix=prefix)
                for meta in batch
            ]
        keys.sort()
        return keys

    async def list(self, prefix: str = "") -> builtins.list[str]:
        obstore, store = self._ensure_store()
        norm_prefix = normalize_prefix(prefix)
        if not norm_prefix:
            full = f"{self._prefix}/" if self._prefix else None
            return await self._list_raw(obstore, store, full)
        dir_full = f"{self._prefix}/{norm_prefix}/" if self._prefix else f"{norm_prefix}/"
        dir_keys = await self._list_raw(obstore, store, dir_full)
        if prefix.endswith("/"):
            return dir_keys
        if dir_keys:
            exact_full = f"{self._prefix}/{norm_prefix}" if self._prefix else norm_prefix
            with s3_errors(obstore, "list", norm_prefix):
                try:
                    await obstore.get_async(store, exact_full, options={"head": True})
                except FileNotFoundError:
                    return dir_keys
            return [norm_prefix, *dir_keys]
        # No such folder, so match names in the parent folder, without reading its subfolders.
        parent = "/".join(p for p in (self._prefix, norm_prefix.rpartition("/")[0]) if p)
        with s3_errors(obstore, "list", norm_prefix):
            listing = await obstore.list_with_delimiter_async(store, parent or None)
        siblings = [self._strip_prefix(meta["path"]) for meta in listing["objects"]]
        return filter_listed_keys(siblings, prefix)

    def url(self, path: str) -> str:
        _, full = self._full_key(path)
        quoted = quote(full, safe="/")
        if self._config.public_url:
            return f"{self._config.public_url.rstrip('/')}/{quoted}"
        if self._config.endpoint:
            base = self._config.endpoint.rstrip("/")
            if self._config.force_path_style is False:
                return f"{base}/{quoted}"  # obstore expects the bucket in the endpoint here
            return f"{base}/{self._config.bucket}/{quoted}"
        return f"https://{self._config.bucket}.s3.{self._config.region}.amazonaws.com/{quoted}"

    def temporary_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
    ) -> SignedRequest:
        """Sign a GET URL; warns on ``filename`` (unsupported by ``obstore.sign``).

        Without static keys, signing can fetch role credentials over the network. Call it through
        ``asyncio.to_thread()`` then, so that it doesn't block the event loop.
        """
        if filename is not None:
            warnings.warn(
                "S3Disk.temporary_url() ignores filename= because obstore.sign() does not support "
                "response-content-disposition overrides; use karu.storage.disk_download() instead.",
                UserWarning,
                stacklevel=2,
            )
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        with s3_errors(obstore, "temporary_url", norm):
            signed_url = obstore.sign(store, "GET", full, expires_in)
        return SignedRequest(
            method="GET", url=str(signed_url), headers={}, expires_at=self._now() + expires_in
        )

    def temporary_upload_url(
        self, path: str, expires_in: timedelta, *, content_type: str | None = None
    ) -> SignedRequest:
        """Sign a PUT URL; see ``temporary_url()`` for use without static keys.

        ``content_type`` is only returned as the header to send. The URL accepts any other type
        too, so check ``stat()`` after the upload when the type matters.
        """
        obstore, store = self._ensure_store()
        norm, full = self._full_key(path)
        with s3_errors(obstore, "temporary_upload_url", norm):
            signed_url = obstore.sign(store, "PUT", full, expires_in)
        headers = {"Content-Type": content_type.strip()} if content_type is not None else {}
        return SignedRequest(
            method="PUT", url=str(signed_url), headers=headers, expires_at=self._now() + expires_in
        )
