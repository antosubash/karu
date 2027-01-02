"""Hardened HTTP streaming routes and response builders for storage disks."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime
from email.utils import formatdate
from pathlib import PurePosixPath
from typing import Any

from karu._internal.errors import PayloadTooLargeError
from karu._internal.scope import require_app
from karu.crypt.types import MissingKeyError
from karu.routing.router import Router
from karu.storage._range import format_etag, maybe_conditional_or_range, validate_media_type
from karu.storage.contracts import (
    Disk,
    FileNotFoundOnDiskError,
    PathConflictError,
    PathTraversalError,
    StorageError,
    StorageForbiddenError,
    VerifiedStorageSignature,
)
from karu.storage.path_safety import normalize_storage_path
from karu.storage.signing import (
    has_signature,
    normalize_url_prefix,
    safe_content_disposition,
)
from karu.web._mime import SANDBOX_CSP
from karu.web.asgi import parse_content_length
from karu.web.request import Request
from karu.web.response import Response, no_content, stream, text

NOSNIFF_VALUE = "nosniff"
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
DEFAULT_PUBLIC_CACHE_CONTROL = "public, max-age=3600"
_MOUNT_MARK = "__karu_storage_mount__"

__all__ = [
    "DEFAULT_MAX_UPLOAD_BYTES",
    "NOSNIFF_VALUE",
    "SANDBOX_CSP",
    "disk_download",
    "disk_file",
    "mount_storage_routes",
]


def _security_headers(
    *,
    public: bool,
    cache_control: str = "",
    size: int | None = None,
    filename: str | None = None,
    disposition: str = "inline",
    etag: str | None = None,
    last_modified: datetime | None = None,
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Content-Security-Policy": SANDBOX_CSP,
        "X-Content-Type-Options": NOSNIFF_VALUE,
    }
    if public:
        headers["Cache-Control"] = cache_control or DEFAULT_PUBLIC_CACHE_CONTROL
    else:
        # Keep the file out of shared caches, where it would outlive the signature or login.
        headers["Cache-Control"] = "private, no-cache"
    if size is not None:
        headers["Content-Length"] = str(size)
        headers["Accept-Ranges"] = "bytes"
    formatted_etag = format_etag(etag)
    if formatted_etag is not None:
        headers["ETag"] = formatted_etag
    if last_modified is not None:
        headers["Last-Modified"] = formatdate(last_modified.timestamp(), usegmt=True)
    if filename is not None:
        headers["Content-Disposition"] = safe_content_disposition(filename, disposition=disposition)
    return headers


def _with_charset(media_type: str) -> str:
    if media_type.startswith("text/") and "charset=" not in media_type.lower():
        return f"{media_type}; charset=utf-8"
    return media_type


def _resolve_disk_arg(disk: Disk | str, caller: str, request: Request | None = None) -> Disk:
    if not isinstance(disk, str):
        return disk
    if request is not None and request.app is not None:
        return request.app.storage.disk(disk)
    return require_app(caller).storage.disk(disk)


async def disk_file(
    disk: Disk | str,
    path: str,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    disposition: str = "inline",
    request: Request | None = None,
) -> Response:
    """Stream a file from ``disk`` (a ``Disk`` or disk name) with CSP, ``nosniff``, and ranges."""
    resolved = _resolve_disk_arg(disk, "karu.storage.disk_file", request)
    norm = normalize_storage_path(path)
    meta = await resolved.stat(norm)
    media_type = _with_charset(validate_media_type(content_type or meta.content_type))
    headers = _security_headers(
        public=_is_public(resolved),
        cache_control=str(getattr(resolved, "cache_control", "")),
        size=meta.size,
        filename=filename,
        disposition=disposition,
        etag=meta.etag,
        last_modified=meta.last_modified,
    )
    if request is not None:
        conditional = maybe_conditional_or_range(resolved, norm, meta, media_type, headers, request)
        if conditional is not None:
            return conditional
    return stream(resolved.get_stream(norm), media_type=media_type, headers=headers)


async def disk_download(
    disk: Disk | str,
    path: str,
    filename: str | None = None,
    *,
    content_type: str | None = None,
    request: Request | None = None,
) -> Response:
    """Stream a file from ``disk`` (a ``Disk`` or disk name) as a safe attachment download."""
    resolved = _resolve_disk_arg(disk, "karu.storage.disk_download", request)
    norm = normalize_storage_path(path)
    download_name = filename if filename is not None else PurePosixPath(norm).name
    return await disk_file(
        resolved,
        norm,
        content_type=content_type,
        filename=download_name,
        disposition="attachment",
        request=request,
    )


def _signature_verifier(disk: Disk) -> Callable[..., VerifiedStorageSignature] | None:
    # Not an isinstance() check on a protocol, which misses wrappers that use __getattr__.
    verify = getattr(disk, "verify_signed_request", None)
    return verify if callable(verify) else None


def _verify_request(
    disk: Disk,
    method: str,
    norm_path: str,
    raw_query: bytes,
    *,
    url_prefix: str,
    content_type: str | None = None,
) -> VerifiedStorageSignature:
    verify = _signature_verifier(disk)
    if verify is None:
        raise StorageForbiddenError("Disk does not support signed route verification.")
    try:
        return verify(
            method, norm_path, raw_query, content_type=content_type, url_prefix=url_prefix
        )
    except MissingKeyError as exc:
        # Without a key no URL can have been signed, so there is nothing to accept.
        raise StorageForbiddenError("Disk does not accept signed requests.") from exc


def _error_response(exc: Exception) -> Response:
    if isinstance(exc, PathTraversalError):
        return text("Invalid storage path.", status=400)
    if isinstance(exc, FileNotFoundOnDiskError):
        return text("File not found.", status=404)
    if isinstance(exc, (StorageForbiddenError, PathConflictError)):
        return text(str(exc), status=exc.status_code)
    if isinstance(exc, PayloadTooLargeError):
        return text("Payload too large.", status=413)
    raise exc


def _is_public(disk: Disk) -> bool:
    return bool(getattr(disk, "public", False))


def _check_verifier_if_private(disk: Disk) -> None:
    if not _is_public(disk) and _signature_verifier(disk) is None:
        raise TypeError(
            f"{type(disk).__name__} does not support signed route verification "
            "(verify_signed_request). Use disk_file()/disk_download() or "
            "disk.temporary_url() instead of mount_storage_routes()."
        )


def _mounted_prefix(pattern: str) -> str | None:
    """Return the path that a mounted route answers under, unless it has a parameter."""
    prefix = pattern.partition("/{path:path}")[0]
    return None if "{" in prefix else prefix


def check_storage_mounts(app: Any, routes: Iterable[Any]) -> tuple[list[Exception], list[str]]:
    """Compare each mounted disk's URLs with its route, and return errors and warnings.

    A disk builds its URLs from its own setting, so a different mount path means links that no
    route answers, and signatures that no route accepts.
    """
    errors: list[Exception] = []
    warnings: list[str] = []
    for route in routes:
        mounted: Disk | str | None = getattr(route.handler, _MOUNT_MARK, None)
        if mounted is None or "PUT" in route.methods:
            continue
        if (prefix := _mounted_prefix(route.pattern.raw)) is None:
            continue
        if isinstance(mounted, str):
            if not app.storage.has(mounted):
                continue  # it may be registered later
            disk = app.storage.disk(mounted)
        else:
            disk = mounted
        label = f"Disk {getattr(disk, '_name', '') or type(disk).__name__!r}"
        try:
            _check_verifier_if_private(disk)
        except TypeError as exc:
            errors.append(exc)
            continue
        own = getattr(disk, "_url_prefix", None)
        if own is None or normalize_url_prefix(own) == normalize_url_prefix(prefix):
            continue
        message = (
            f"{label} is mounted at {prefix or '/'!r}, but its URLs are under "
            f"{normalize_url_prefix(own) or '/'!r}. Give mount_storage_routes() the same prefix= "
            "as the path in the disk's URL setting, such as STORAGE_LOCAL_URL."
        )
        if not _is_public(disk):
            errors.append(ValueError(message))
        elif not getattr(disk, "_base_url", ""):  # a full URL may be a CDN that maps the path
            warnings.append(message)
    return errors, warnings


def mount_storage_routes(
    router: Router,
    disk: Disk | str,
    *,
    prefix: str = "/storage",
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
) -> None:
    """Mount hardened ``GET|HEAD`` and signed ``PUT`` routes for a storage disk or disk name.

    Note: non-multipart ``PUT`` bodies are also bounded by the kernel's
    ``SERVER_MAX_BODY_BYTES`` (default 10 MiB); raise it if accepting larger uploads
    up to ``max_upload_bytes``.
    """
    route_prefix = normalize_url_prefix(prefix)
    route_uri = f"{route_prefix}/{{path:path}}"
    if isinstance(disk, str):
        if not disk.strip():
            raise StorageError("Disk name must be a non-empty string.")
        fixed_disk: Disk | None = None
        disk_name: str | None = disk
    else:
        _check_verifier_if_private(disk)
        fixed_disk = disk
        disk_name = None

    def _resolve_disk(request: Request) -> Disk:
        if fixed_disk is not None:
            return fixed_disk
        if disk_name is None:
            raise StorageError("Storage disk name is missing.")
        if request.app is None:
            raise StorageError(f"Cannot resolve storage disk {disk_name!r} without an active App.")
        resolved: Disk = request.app.storage.disk(disk_name)
        _check_verifier_if_private(resolved)
        return resolved

    def _prefix_of(request: Request) -> str:
        # The pattern includes the prefixes of the route groups around the mount.
        mounted = _mounted_prefix(request.route_pattern) if request.route_pattern else None
        return route_prefix if mounted is None else mounted

    async def _serve(request: Request) -> Response:
        try:
            active_disk = _resolve_disk(request)
            norm = normalize_storage_path(request.path_value("path"))
            signed_filename: str | None = None
            if not _is_public(active_disk) or has_signature(request.raw_query):
                sig_method = "GET" if request.method == "HEAD" else request.method
                verified = _verify_request(
                    active_disk,
                    sig_method,
                    norm,
                    request.raw_query,
                    url_prefix=_prefix_of(request),
                )
                signed_filename = verified.filename
            return await disk_file(
                active_disk,
                norm,
                filename=signed_filename,
                disposition="attachment" if signed_filename is not None else "inline",
                request=request,
            )
        except Exception as exc:
            return _error_response(exc)

    async def _upload(request: Request) -> Response:
        try:
            active_disk = _resolve_disk(request)
            norm = normalize_storage_path(request.path_value("path"))
            req_ct = request.headers.get("content-type")
            _verify_request(
                active_disk,
                "PUT",
                norm,
                request.raw_query,
                content_type=req_ct,
                url_prefix=_prefix_of(request),
            )
            if (
                "content-length" in request.headers
                and parse_content_length(request.headers) is None
            ):
                return text("Invalid Content-Length header.", status=400)
            await active_disk.put_stream(
                norm,
                request.stream_limited(max_upload_bytes),
                content_type=req_ct,
            )
            return no_content()
        except Exception as exc:
            return _error_response(exc)

    setattr(_serve, _MOUNT_MARK, disk)
    router.match(("GET", "HEAD"), route_uri, _serve)
    router.put(route_uri, _upload)
