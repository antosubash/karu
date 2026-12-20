"""Hardened HTTP streaming routes and response builders for storage disks."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from karu._internal.errors import (
    ExpiredSignatureError,
    PayloadTooLargeError,
)
from karu._internal.errors import (
    InvalidSignatureError as CoreInvalidSignatureError,
)
from karu.routing.router import Router
from karu.storage.contracts import (
    Disk,
    FileNotFoundOnDiskError,
    PathTraversalError,
    StorageForbiddenError,
)
from karu.storage.path_safety import normalize_storage_path
from karu.storage.signing import safe_content_disposition
from karu.web.request import Request
from karu.web.response import Response, no_content, stream, text

SANDBOX_CSP = "sandbox; default-src 'none'"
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
) -> dict[str, str]:
    headers: dict[str, str] = {
        "Content-Security-Policy": SANDBOX_CSP,
        "X-Content-Type-Options": NOSNIFF_VALUE,
    }
    if size is not None:
        headers["Content-Length"] = str(size)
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
) -> Response:
    """Stream a file from ``disk`` with sandbox CSP and ``nosniff`` headers."""
    norm = normalize_storage_path(path)
    meta = await disk.stat(norm)
    media_type = content_type or meta.content_type
    headers = _security_headers(size=meta.size, filename=filename, disposition=disposition)
    return stream(disk.get_stream(norm), media_type=media_type, headers=headers)


async def disk_download(
    disk: Disk,
    path: str,
    filename: str | None = None,
    *,
    content_type: str | None = None,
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
    )


def _verify_request(
    disk: Disk,
    method: str,
    norm_path: str,
    raw_query: bytes,
    *,
    content_type: str | None = None,
) -> Any:
    verifier = getattr(disk, "verify_signed_request", None)
    if not callable(verifier):
        raise StorageForbiddenError("Disk does not support signed route verification.")
    return verifier(method, norm_path, raw_query, content_type=content_type)


def _error_response(exc: Exception) -> Response:
    if isinstance(exc, PathTraversalError):
        return text("Invalid storage path.", status=400)
    if isinstance(exc, FileNotFoundOnDiskError):
        return text("File not found.", status=404)
    if isinstance(exc, (StorageForbiddenError, ExpiredSignatureError, CoreInvalidSignatureError)):
        return text(str(exc) or "Forbidden.", status=403)
    if isinstance(exc, PayloadTooLargeError):
        return text("Payload too large.", status=413)
    raise exc


def mount_storage_routes(
    router: Router,
    disk: Disk,
    *,
    prefix: str = "/storage",
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
) -> None:
    """Mount hardened ``GET|HEAD`` and signed ``PUT`` routes for a storage disk."""
    route_prefix = "/" + prefix.strip().strip("/") if prefix.strip().strip("/") else ""
    route_uri = f"{route_prefix}/{{path...}}"
    is_public = bool(getattr(disk, "public", False))
    if not is_public and not callable(getattr(disk, "verify_signed_request", None)):
        raise TypeError(
            f"{type(disk).__name__} does not support signed route verification "
            "(verify_signed_request). Use disk_file()/disk_download() or "
            "disk.temporary_url() instead of mount_storage_routes()."
        )

    async def _serve(request: Request) -> Response:
        try:
            norm = normalize_storage_path(request.path_value("path"))
            signed_filename: str | None = None
            has_query_sig = b"signature" in request.raw_query.lower()
            if not is_public or has_query_sig:
                sig_method = "GET" if request.method == "HEAD" else request.method
                verified = _verify_request(disk, sig_method, norm, request.raw_query)
                signed_filename = verified.filename
            return await disk_file(
                disk,
                norm,
                filename=signed_filename,
                disposition="attachment" if signed_filename is not None else "inline",
            )
        except Exception as exc:
            return _error_response(exc)

    async def _upload(request: Request) -> Response:
        try:
            norm = normalize_storage_path(request.path_value("path"))
            req_ct = request.headers.get("content-type")
            _verify_request(disk, "PUT", norm, request.raw_query, content_type=req_ct)
            cl_header = request.headers.get("content-length")
            if cl_header is not None:
                try:
                    if int(cl_header) > max_upload_bytes:
                        return text("Payload too large.", status=413)
                except ValueError:
                    return text("Invalid Content-Length header.", status=400)
            body = await request.body()
            if len(body) > max_upload_bytes:
                return text("Payload too large.", status=413)
            await disk.put(norm, body, content_type=req_ct)
            return no_content()
        except Exception as exc:
            return _error_response(exc)

    router.match(("GET", "HEAD"), route_uri, _serve)
    router.put(route_uri, _upload)
