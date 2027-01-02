"""Pure ASGI HTTP kernel, request/response primitives, proxy handling, and error rendering."""

from starlette.datastructures import UploadFile

from karu._internal.errors import (
    BadRequestError,
    CSRFTokenMismatchError,
    ExpiredSignatureError,
    ForbiddenError,
    HttpError,
    InvalidSignatureError,
    MethodNotAllowedError,
    NotFoundError,
    PayloadTooLargeError,
    RequestTimeoutError,
    TooManyAttemptsError,
    UnauthorizedError,
    ValidationError,
)
from karu.web._page import BUILT_IN_STYLE_SOURCE
from karu.web.body import ASGIReceive, BoundedReceive, Limits
from karu.web.errors import SECRET_HEADERS, Errors, render_error, scrub_headers
from karu.web.input import InputTransform
from karu.web.kernel import Kernel
from karu.web.proxy import FORWARDED_HEADERS, Proxies, ip_network, parse_proxies
from karu.web.request import LifecycleHook, Request
from karu.web.response import (
    Response,
    SSEEvent,
    StreamFactory,
    abort,
    back,
    created,
    download,
    event_stream,
    fail,
    file,
    html,
    is_safe_redirect,
    json_response,
    json_stream,
    no_content,
    redirect,
    redirect_route,
    stream,
    text,
)
from karu.web.send import ASGISend
from karu.web.static import public_asset_handler
from karu.web.websocket import KaruWebSocket, WebSocket, WebSocketDisconnect

__all__ = [
    "BUILT_IN_STYLE_SOURCE",
    "FORWARDED_HEADERS",
    "SECRET_HEADERS",
    "ASGIReceive",
    "ASGISend",
    "BadRequestError",
    "BoundedReceive",
    "CSRFTokenMismatchError",
    "Errors",
    "ExpiredSignatureError",
    "ForbiddenError",
    "HttpError",
    "InputTransform",
    "InvalidSignatureError",
    "KaruWebSocket",
    "Kernel",
    "LifecycleHook",
    "Limits",
    "MethodNotAllowedError",
    "NotFoundError",
    "PayloadTooLargeError",
    "Proxies",
    "Request",
    "RequestTimeoutError",
    "Response",
    "SSEEvent",
    "StreamFactory",
    "TooManyAttemptsError",
    "UnauthorizedError",
    "UploadFile",
    "ValidationError",
    "WebSocket",
    "WebSocketDisconnect",
    "abort",
    "back",
    "created",
    "download",
    "event_stream",
    "fail",
    "file",
    "html",
    "ip_network",
    "is_safe_redirect",
    "json_response",
    "json_stream",
    "no_content",
    "parse_proxies",
    "public_asset_handler",
    "redirect",
    "redirect_route",
    "render_error",
    "scrub_headers",
    "stream",
    "text",
]
