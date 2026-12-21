"""URL generator supporting named routes, RouteKeyable params, and signed URLs."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from karu._internal.clock import ensure_utc
from karu._internal.errors import InvalidSignatureError
from karu._internal.protocols import Clock, EncrypterProtocol, RouteKeyable
from karu._internal.routepattern import CompiledPattern, format_pattern, parse_pattern
from karu.crypt.types import MissingKeyError
from karu.date import now as date_now
from karu.urls.signed import EXPIRES_PARAM, SIGNATURE_PARAM, sign_bytes
from karu.urls.signed import verify as verify_signed


@dataclass(frozen=True, slots=True)
class ResolvedRoute:
    """Resolved named route pattern and optional fixed host/domain."""

    pattern: CompiledPattern
    domain: str | None = None


type RouteResolver = Callable[[str], ResolvedRoute | CompiledPattern | str | None]

_RESERVED_QUERY = frozenset({SIGNATURE_PARAM, EXPIRES_PARAM})

__all__ = ["Generator", "ResolvedRoute", "RouteResolver"]


def _is_absolute_url(path: str) -> bool:
    if path.startswith("//"):
        return True
    parts = urlsplit(path)
    return bool(parts.scheme) and (bool(parts.netloc) or parts.scheme in ("mailto", "tel"))


def _normalize_path(path: str) -> str:
    if not path:
        return "/"
    prefixed = path if path.startswith("/") else "/" + path
    return quote(prefixed, safe="/%")


def _encode_query(query: Mapping[str, Any] | None) -> str:
    if not query:
        return ""
    pairs: list[tuple[str, str]] = []
    for key, val in query.items():
        if val is None:
            continue
        if isinstance(val, (list, tuple)):
            for item in val:
                pairs.append((str(key), str(item)))
        else:
            pairs.append((str(key), str(val)))
    return urlencode(pairs, quote_via=quote)


def _reject_reserved(query: Mapping[str, Any] | None) -> None:
    if not query:
        return
    for key in query:
        if str(key).lower() in _RESERVED_QUERY:
            raise ValueError(f"Reserved query parameter {key!r} cannot be supplied by caller.")


def _bind_route_params(
    pattern: CompiledPattern,
    params: tuple[Any, ...],
    named_params: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind RouteKeyable params by key name (any order), positional args, and extra query."""
    param_set = set(pattern.param_names)
    resolved: dict[str, Any] = {}
    extra_query: dict[str, Any] = {}

    for key, val in named_params.items():
        if key in param_set:
            resolved[key] = val.route_key() if isinstance(val, RouteKeyable) else val
        else:
            extra_query[key] = val

    remaining_positional: list[Any] = []
    for item in params:
        if isinstance(item, RouteKeyable):
            key_name = item.route_key_name()
            if key_name in param_set and key_name not in resolved:
                resolved[key_name] = item.route_key()
                continue
        remaining_positional.append(item)

    unbound = [name for name in pattern.param_names if name not in resolved]
    if len(remaining_positional) > len(unbound):
        raise ValueError(
            f"Too many positional parameters for route {pattern.raw!r}: "
            f"expected at most {len(unbound)}, got {len(remaining_positional)}."
        )
    for name, item in zip(unbound, remaining_positional, strict=False):
        resolved[name] = item.route_key() if isinstance(item, RouteKeyable) else item

    return resolved, extra_query


class Generator:
    """Application-scoped URL builder and signed-URL verifier."""

    def __init__(
        self,
        root: str,
        *,
        route_resolver: RouteResolver | None = None,
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
        ignore: Sequence[str] = (),
    ) -> None:
        self.root = root.rstrip("/")
        self._route_resolver = route_resolver
        self._encrypter = encrypter
        self._clock = clock
        self._ignore: tuple[str, ...] = tuple(ignore)

    def _now(self) -> datetime:
        if self._clock is not None:
            return ensure_utc(self._clock.now())
        return date_now()

    def _require_encrypter(self) -> EncrypterProtocol:
        if self._encrypter is None:
            raise MissingKeyError("URL Generator requires an encrypter for signing/verifying.")
        return self._encrypter

    def _resolve(self, name: str) -> ResolvedRoute | None:
        if self._route_resolver is None:
            return None
        found = self._route_resolver(name)
        if found is None:
            return None
        if isinstance(found, ResolvedRoute):
            return found
        if isinstance(found, CompiledPattern):
            return ResolvedRoute(pattern=found)
        return ResolvedRoute(pattern=parse_pattern(found))

    def _root_for(self, domain: str | None) -> str:
        if not domain or "*" in domain:
            return self.root
        scheme = urlsplit(self.root).scheme or "http"
        return f"{scheme}://{domain}"

    def _build_url(self, raw_path: str, raw_query: str, *, domain: str | None = None) -> str:
        root = self._root_for(domain)
        return f"{root}{raw_path}?{raw_query}" if raw_query else f"{root}{raw_path}"

    def _sign_url(
        self,
        path: str,
        query: Mapping[str, Any] | None,
        *,
        expires_at: datetime | None = None,
        domain: str | None = None,
    ) -> str:
        _reject_reserved(query)
        encrypter = self._require_encrypter()
        raw_path = _normalize_path(path)
        params: dict[str, Any] = dict(query) if query else {}
        if expires_at is not None:
            params[EXPIRES_PARAM] = str(int(ensure_utc(expires_at).timestamp()))
        raw_query = _encode_query(params)
        signature = sign_bytes(
            raw_path.encode("utf-8"),
            raw_query.encode("utf-8"),
            encrypter,
            ignore=self._ignore,
        )
        sig_part = f"{SIGNATURE_PARAM}={signature}"
        full_query = f"{raw_query}&{sig_part}" if raw_query else sig_part
        return self._build_url(raw_path, full_query, domain=domain)

    def has(self, name: str) -> bool:
        """Return True if a named route exists in the resolver."""
        return self._resolve(name) is not None

    def to(self, path: str, query: Mapping[str, Any] | None = None) -> str:
        """Build an absolute URL for path with optional query parameters.

        Already-absolute URLs (``https://...``, ``mailto:...``, ``//cdn...``) are returned
        unchanged (plus ``query``), like Laravel's ``url()->to()``; route helpers such as
        ``route()`` and ``signed_route()`` already return absolute URLs.
        """
        if _is_absolute_url(path):
            encoded = _encode_query(query)
            if not encoded:
                return path
            return f"{path}{'&' if '?' in path else '?'}{encoded}"
        return self._build_url(_normalize_path(path), _encode_query(query))

    def _resolve_route_parts(
        self,
        name: str,
        params: tuple[Any, ...],
        named_params: Mapping[str, Any],
    ) -> tuple[str, dict[str, Any], str | None]:
        resolved = self._resolve(name)
        if resolved is None:
            raise KeyError(f"Route {name!r} is not defined.")
        bound, extra_query = _bind_route_params(resolved.pattern, params, named_params)
        return format_pattern(resolved.pattern, bound), extra_query, resolved.domain

    def route(self, name: str, *params: Any, **named_params: Any) -> str:
        """Build an absolute URL for a named route."""
        path, extra_query, domain = self._resolve_route_parts(name, params, named_params)
        return self._build_url(path, _encode_query(extra_query), domain=domain)

    def signed_route(self, name: str, *params: Any, **named_params: Any) -> str:
        """Build a permanently signed URL for a named route."""
        path, extra_query, domain = self._resolve_route_parts(name, params, named_params)
        return self._sign_url(path, extra_query, domain=domain)

    def temporary_signed_route(
        self,
        name: str,
        lifetime: timedelta | float | int,
        *params: Any,
        **named_params: Any,
    ) -> str:
        """Build a signed route URL expiring after lifetime."""
        delta = lifetime if isinstance(lifetime, timedelta) else timedelta(seconds=lifetime)
        return self.temporary_signed_route_until(name, self._now() + delta, *params, **named_params)

    def temporary_signed_route_until(
        self,
        name: str,
        expires: datetime,
        *params: Any,
        **named_params: Any,
    ) -> str:
        """Build a signed route URL expiring at the given UTC datetime."""
        path, extra_query, domain = self._resolve_route_parts(name, params, named_params)
        return self._sign_url(path, extra_query, expires_at=expires, domain=domain)

    def temporary_signed_url(
        self,
        path: str,
        lifetime: timedelta | float | int,
        query: Mapping[str, Any] | None = None,
    ) -> str:
        """Build a signed URL for path expiring after lifetime."""
        delta = lifetime if isinstance(lifetime, timedelta) else timedelta(seconds=lifetime)
        return self.temporary_signed_url_until(path, self._now() + delta, query=query)

    def temporary_signed_url_until(
        self,
        path: str,
        expires: datetime,
        query: Mapping[str, Any] | None = None,
    ) -> str:
        """Build a signed URL for path expiring at the given UTC datetime."""
        return self._sign_url(path, query, expires_at=expires)

    def verify(
        self,
        raw_path: str | bytes,
        raw_query: str | bytes,
        *,
        ignore: Sequence[str] = (),
    ) -> None:
        """Verify raw ASGI path and query bytes against active/previous signing keys."""
        merged_ignore = (*self._ignore, *ignore)
        verify_signed(
            raw_path,
            raw_query,
            encrypter=self._require_encrypter(),
            clock=self._clock,
            ignore=merged_ignore,
        )

    def verify_request(self, request: Any, *, ignore: Sequence[str] = ()) -> None:
        """Verify an incoming request using its raw ASGI raw_path and query_string bytes."""
        scope = getattr(request, "scope", None)
        if isinstance(scope, Mapping) and "raw_path" in scope and "query_string" in scope:
            raw_path = scope["raw_path"]
            raw_query = scope["query_string"]
        elif hasattr(request, "raw_path") and hasattr(request, "raw_query"):
            raw_path = request.raw_path
            raw_query = request.raw_query
        else:
            raise InvalidSignatureError("Request does not expose raw ASGI path/query bytes.")
        self.verify(raw_path, raw_query, ignore=ignore)
