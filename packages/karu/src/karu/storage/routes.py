"""Hardened HTTP streaming routes and response builders for storage disks."""

from __future__ import annotations

import functools
import inspect
from datetime import datetime
from email.utils import formatdate
from pathlib import PurePosixPath
from typing import Any

from karu._internal.errors import (
    ExpiredSignatureError,
    InvalidSignatureError,
    PayloadTooLargeError,
)
from karu.routing.router import Router
from karu.storage._range import format_etag, maybe_conditional_or_range, validate_media_type
from karu.storage.contracts import (
    Disk,
    FileNotFoundOnDiskError,
    PathTraversalError,
    StorageError,
    StorageForbiddenError,
)
from karu.storage.path_safety import normalize_storage_path
from karu.storage.signing import normalize_url_prefix, safe_content_disposition
from karu.web._mime import SANDBOX_CSP
from karu.web.request import Request
from karu.web.response import Response, no_content, stream, text

NOSNIFF_VALUE = "nosniff"
DEFAULT_MAX_UPLOAD_BYTES = 50 * 1024 * 1024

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


async def disk_file(
    disk: Disk,
    path: str,
    *,
    content_type: str | None = None,
    filename: str | None = None,
    disposition: str = "inline",
    request: Request | None = None,
) -> Response:
    """Stream a file from ``disk`` with sandbox CSP, ``nosniff``, ETag, and range support."""
    norm = normalize_storage_path(path)
    meta = await disk.stat(norm)
    media_type = validate_media_type(content_type or meta.content_type)
    headers = _security_headers(
        size=meta.size,
        filename=filename,
        disposition=disposition,
        etag=meta.etag,
        last_modified=meta.last_modified,
    )
    if request is not None:
        conditional = maybe_conditional_or_range(disk, norm, meta, media_type, headers, request)
        if conditional is not None:
            return conditional
    return stream(disk.get_stream(norm), media_type=media_type, headers=headers)


async def disk_download(
    disk: Disk,
    path: str,
    filename: str | None = None,
    *,
    content_type: str | None = None,
    request: Request | None = None,
) -> Response:
    """Stream a file from ``disk`` as a safe attachment download."""
    norm = normalize_storage_path(path)
    download_name = filename if filename is not None else PurePosixPath(norm).name
    return await disk_file(
        disk,
        norm,
        content_type=content_type,
        filename=download_name,
        disposition="attachment",
        request=request,
    )


@functools.lru_cache(maxsize=64)
def _accepts_url_prefix_cached(func: Any) -> bool:
    try:
        sig = inspect.signature(func)
    except (TypeError, ValueError):
        return False
    return "url_prefix" in sig.parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


def _supports_url_prefix(verifier: Any) -> bool:
    target = getattr(verifier, "__func__", verifier)
    try:
        return _accepts_url_prefix_cached(target)
    except TypeError:
        try:
            sig = inspect.signature(verifier)
        except (TypeError, ValueError):
            return False
        return "url_prefix" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )


def _verify_request(
    disk: Disk,
    method: str,
    norm_path: str,
    raw_query: bytes,
    *,
    content_type: str | None = None,
    url_prefix: str | None = None,
) -> Any:
    verifier = getattr(disk, "verify_signed_request", None)
    if not callable(verifier):
        raise StorageForbiddenError("Disk does not support signed route verification.")
    if url_prefix is not None and _supports_url_prefix(verifier):
        return verifier(
            method,
            norm_path,
            raw_query,
            content_type=content_type,
            url_prefix=url_prefix,
        )
    return verifier(method, norm_path, raw_query, content_type=content_type)


def _error_response(exc: Exception) -> Response:
    if isinstance(exc, PathTraversalError):
        return text("Invalid storage path.", status=400)
    if isinstance(exc, FileNotFoundOnDiskError):
        return text("File not found.", status=404)
    if isinstance(exc, (StorageForbiddenError, ExpiredSignatureError, InvalidSignatureError)):
        return text(str(exc) or "Forbidden.", status=403)
    if isinstance(exc, PayloadTooLargeError):
        return text("Payload too large.", status=413)
    raise exc


def _check_verifier_if_private(disk: Disk) -> None:
    is_public = bool(getattr(disk, "public", False))
    if not is_public and not callable(getattr(disk, "verify_signed_request", None)):
        raise TypeError(
            f"{type(disk).__name__} does not support signed route verification "
            "(verify_signed_request). Use disk_file()/disk_download() or "
            "disk.temporary_url() instead of mount_storage_routes()."
        )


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
    route_uri = f"{route_prefix}/{{path...}}"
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

    async def _serve(request: Request) -> Response:
        try:
            active_disk = _resolve_disk(request)
            is_public = bool(getattr(active_disk, "public", False))
            norm = normalize_storage_path(request.path_value("path"))
            signed_filename: str | None = None
            has_query_sig = b"signature" in request.raw_query.lower()
            if not is_public or has_query_sig:
                sig_method = "GET" if request.method == "HEAD" else request.method
                verified = _verify_request(
                    active_disk, sig_method, norm, request.raw_query, url_prefix=route_prefix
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
                url_prefix=route_prefix,
            )
            cl_header = request.headers.get("content-length")
            if cl_header is not None:
                try:
                    if int(cl_header) > max_upload_bytes:
                        return text("Payload too large.", status=413)
                except ValueError:
                    return text("Invalid Content-Length header.", status=400)
            await active_disk.put_stream(
                norm,
                request.stream_limited(max_upload_bytes),
                content_type=req_ct,
            )
            return no_content()
        except Exception as exc:
            return _error_response(exc)

    router.match(("GET", "HEAD"), route_uri, _serve)
    router.put(route_uri, _upload)
