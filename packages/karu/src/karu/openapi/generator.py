"""OpenAPI 3.1.0 document generator from a compiled Karu App."""

from __future__ import annotations

import inspect
import re
import warnings
from collections.abc import Collection, Mapping
from typing import Any, Union, get_args, get_origin, get_type_hints

from starlette.datastructures import UploadFile

from karu._internal.annotations import declared_fields, iter_types, union_choices, unwrap
from karu._internal.routepattern import WEBSOCKET_METHOD, Segment, normalize_uri
from karu.openapi._chat import ChatRequest
from karu.openapi.analysis import SourceCache, analyze_handler
from karu.openapi.config import OpenAPIConfig, OpenAPIMeta, configured_openapi, merge_meta
from karu.openapi.decorator import get_handler_openapi
from karu.openapi.introspect import BEARER_SCHEME, inspect_route_middleware
from karu.openapi.responses import build_responses
from karu.openapi.schema import SchemaRegistry, is_schema_candidate, path_param_schema
from karu.pagination.cursor import CursorPaginator
from karu.web.request import Request
from karu.web.response import Response

__all__ = ["generate_openapi"]

_IGNORED_METHODS = frozenset({"HEAD", "OPTIONS", WEBSOCKET_METHOD})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_METHOD_ORDER: tuple[str, ...] = ("get", "post", "put", "patch", "delete", "trace")
_VERSION_RE = re.compile(r"v\d+")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_]+")


def _safe_type_hints(handler: Any) -> dict[str, Any]:
    target = inspect.unwrap(handler)
    try:
        return dict(get_type_hints(target, include_extras=True))
    except Exception:
        raw = getattr(target, "__annotations__", None)
        return dict(raw) if isinstance(raw, Mapping) else {}


def _openapi_path(segments: tuple[Segment, ...]) -> str:
    if not segments:
        return "/"
    parts: list[str] = []
    for seg in segments:
        if seg.kind == "static":
            parts.append(seg.value)
        else:
            parts.append(f"{{{seg.value}}}")
    return "/" + "/".join(parts)


def _docstring_summary_and_desc(handler: Any) -> tuple[str | None, str | None]:
    doc = inspect.getdoc(handler)
    if not doc:
        return None, None
    lines = doc.splitlines()
    summary = lines[0].strip() if lines else ""
    rest = "\n".join(lines[1:]).strip()
    return (summary or None), (rest or None)


def _is_request_type(tp: Any) -> bool:
    return tp is Request or (isinstance(tp, type) and issubclass(tp, Request))


def _is_response_type(tp: Any) -> bool:
    return tp is Response or (isinstance(tp, type) and issubclass(tp, Response))


def _infer_request_body_type(
    handler: Any,
    hints: Mapping[str, Any],
    path_param_names: frozenset[str],
) -> Any:
    try:
        sig = inspect.signature(handler)
    except (TypeError, ValueError):
        return None
    for name in sig.parameters:
        if name in path_param_names or name in ("self", "cls"):
            continue
        ann = hints.get(name)
        if ann is None or _is_request_type(ann):
            continue
        if is_schema_candidate(ann):
            return ann
    return None


def _infer_return_type(hints: Mapping[str, Any]) -> Any:
    ret = hints.get("return")
    if ret is None or _is_response_type(unwrap(ret)):
        return None
    if any(_is_response_type(unwrap(tp)) for tp in union_choices(ret)):  # content unknown
        rest = tuple(tp for tp in get_args(ret) if not _is_response_type(unwrap(tp)))
        ret = Union[rest] if rest else None  # noqa: UP007
    return ret if is_schema_candidate(ret) else None


def _build_operation_id(
    method: str,
    route_name: str,
    path: str,
    handler: Any,
    used_ids: set[str],
    *,
    explicit: str | None = None,
    several_methods: bool = False,
) -> str:
    """Name the operation: generated clients use the name for their functions."""
    slug = _SLUG_RE.sub("_", route_name).strip("_")
    if explicit:
        base = explicit
    elif slug:
        base = f"{method.lower()}_{slug}" if several_methods else slug
    else:
        handler_name = getattr(handler, "__name__", "handler")
        path_slug = _SLUG_RE.sub("_", path.strip("/")).strip("_") or "root"
        base = f"{method.lower()}_{handler_name}_{path_slug}"
    candidate = base
    idx = 2
    while candidate in used_ids:
        candidate = f"{base}_{idx}"
        idx += 1
    used_ids.add(candidate)
    return candidate


def _default_tags(route_name: str, segments: tuple[Segment, ...]) -> list[str]:
    """Group by the resource: ``api.v1.entries.store`` and ``/api/v1/entries`` are "entries"."""
    parts = route_name.split(".")
    if len(parts) > 1:
        return [parts[-2]]
    for seg in segments:
        if seg.kind == "static" and seg.value != "api" and not _VERSION_RE.fullmatch(seg.value):
            return [seg.value]
    return []


def _warn_unknown_models(route: str, *, query: bool, body: bool) -> None:
    for missing, option in ((query, "query"), (body, "request_body")):
        if missing:
            warnings.warn(
                f"OpenAPI can't tell which model {route} validates. "
                f"Declare it with .openapi({option}=Model).",
                stacklevel=3,
            )


def _excluded_paths(app: Any) -> set[str]:
    routes = app.options.routes
    return {normalize_uri(path) for path in (routes.health, routes.ready) if path and path.strip()}


def _is_multipart(body: Any) -> bool:
    return any(
        part is UploadFile
        for annotation in declared_fields(body).values()
        for part in iter_types(annotation)
    )


def _security_scheme(app: Any, name: str) -> dict[str, Any]:
    if name == BEARER_SCHEME:
        return {"type": "http", "scheme": "bearer"}
    return {"type": "apiKey", "in": "cookie", "name": app.config.session.cookie}


def _format_servers(cfg: OpenAPIConfig) -> list[dict[str, Any]]:
    servers: list[dict[str, Any]] = []
    for item in cfg.servers:
        if isinstance(item, str):
            servers.append({"url": item})
        elif isinstance(item, Mapping):
            servers.append(dict(item))
    return servers


def _path_parameters(
    segments: tuple[Segment, ...], param_types: Mapping[str, str], hints: Mapping[str, Any]
) -> list[dict[str, Any]]:
    return [
        {
            "name": seg.value,
            "in": "path",
            "required": True,
            "schema": path_param_schema(seg.value, param_types.get(seg.value), hints),
        }
        for seg in segments
        if seg.kind != "static"
    ]


def _request_body(spec: Any, meta: OpenAPIMeta, registry: SchemaRegistry) -> dict[str, Any]:
    inferred_type = "multipart/form-data" if _is_multipart(spec) else "application/json"
    content_type = meta.request_content_type or inferred_type
    return {"required": True, "content": {content_type: {"schema": registry.schema_for(spec)}}}


def _sorted_paths(
    paths: Mapping[str, dict[str, dict[str, Any]]],
) -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for path, item in sorted(paths.items()):
        known = [method for method in _METHOD_ORDER if method in item]
        out[path] = {method: item[method] for method in (*known, *sorted(item.keys() - known))}
    return out


def _build_components(
    app: Any, cfg: OpenAPIConfig, registry: SchemaRegistry, used_schemes: Collection[str]
) -> dict[str, Any]:
    components: dict[str, Any] = {}
    if schemas := registry.resolve():
        components["schemas"] = schemas
    schemes = {name: dict(spec) for name, spec in (cfg.security_schemes or {}).items()}
    for name in used_schemes:
        schemes.setdefault(name, _security_scheme(app, name))
    if schemes:
        components["securitySchemes"] = dict(sorted(schemes.items()))
    return components


def _describe_stream(responses: dict[str, dict[str, Any]]) -> None:
    """Say that a chat's answer is a stream of events, unless the app described it itself."""
    answer = responses.get("200")
    if answer is not None and "content" not in answer:
        answer["content"] = {"text/event-stream": {"schema": {"type": "string"}}}


def generate_openapi(app: Any, config: OpenAPIConfig | None = None) -> dict[str, Any]:
    """Generate a deterministic OpenAPI 3.1.0 document dict from a Karu App."""
    cfg = config or configured_openapi(app.options, app.config)
    registry = SchemaRegistry()
    excluded = _excluded_paths(app)
    used_op_ids: set[str] = set()
    used_schemes: set[str] = set()
    paths_map: dict[str, dict[str, dict[str, Any]]] = {}
    errors_config = getattr(app.options, "errors", None)
    known_error_shape = getattr(errors_config, "render", None) is None
    source_cache: SourceCache = {}

    for route in app._router.routes:
        handler_meta = get_handler_openapi(route.handler)
        route_meta = route.openapi
        has_explicit_meta = handler_meta is not None or route_meta is not None
        meta = merge_meta(handler_meta, route_meta)

        if meta.include_in_schema is False:
            continue
        if not cfg.include_unannotated and not has_explicit_meta:
            continue

        methods = [m for m in route.methods if m not in _IGNORED_METHODS]
        if not methods:
            continue

        hints = _safe_type_hints(route.handler)
        if meta.summary is None or meta.description is None:
            doc_summary, doc_desc = _docstring_summary_and_desc(route.handler)
        else:
            doc_summary, doc_desc = None, None
        path_param_names = frozenset(route.pattern.param_names)
        mw_hints = inspect_route_middleware(app, route)

        has_body_method = any(m in _BODY_METHODS for m in methods)
        needs_inferred_body = meta.request_body is None and has_body_method
        inferred_body = (
            _infer_request_body_type(route.handler, hints, path_param_names)
            if needs_inferred_body
            else None
        )
        facts = analyze_handler(route.handler, source_cache=source_cache)
        if needs_inferred_body and inferred_body is None:
            inferred_body = facts.body or (ChatRequest if facts.chat else None)

        effective_query = meta.query if meta.query is not None else facts.query
        # validate() reads the query string when the request has no body.
        if effective_query is None and not has_body_method:
            effective_query = facts.body
        query_params = registry.query_parameters_for(effective_query)
        # A mapping names extra parameters, so the validated model keeps its own.
        validated = facts.query or (None if has_body_method else facts.body)
        if isinstance(meta.query, Mapping) and validated is not None:
            named = {p["name"] for p in query_params}
            query_params += [
                p for p in registry.query_parameters_for(validated) if p["name"] not in named
            ]
            effective_query = validated

        named = {p["name"] for p in query_params}
        query_params += registry.query_parameters_for(
            dict.fromkeys(sorted(facts.cursors - named), str)
        )

        unknown_read = facts.unknown_body and not has_body_method
        _warn_unknown_models(
            f"{'/'.join(methods)} {route.pattern.raw}",
            query=(facts.unknown_query or unknown_read) and meta.query is None,
            body=facts.unknown_body and needs_inferred_body and inferred_body is None,
        )

        inferred_return = _infer_return_type(hints)
        errors = set(facts.raised)
        if facts.chat:
            errors |= {401, 404, 415, 422}
        if mw_hints.auth_schemes:
            errors.add(401)
        if mw_hints.verified_email or mw_hints.token_scopes:
            errors |= {401, 403}
        if mw_hints.throttled:
            errors.add(429)
        if get_origin(meta.response) is CursorPaginator or meta.response is CursorPaginator:
            errors.add(400)
        validates_query = effective_query is not None and declared_fields(effective_query)
        if mw_hints.precognitive or validates_query:
            errors.add(422)

        for variant_segments in route.variants or (route.pattern.segments,):
            oa_path = _openapi_path(variant_segments)
            if oa_path in excluded:
                continue

            path_params = _path_parameters(variant_segments, route.param_types, hints)
            all_params = [*path_params, *query_params]

            path_item = paths_map.setdefault(oa_path, {})
            for method in methods:
                m_lower = method.lower()
                if m_lower in path_item:
                    warnings.warn(
                        f"OpenAPI describes only the first of several routes for {method} "
                        f"{oa_path}. They differ by domain or constraint, which OpenAPI paths "
                        "can't express; hide the others with .openapi(include_in_schema=False).",
                        stacklevel=2,
                    )
                    continue
                op: dict[str, Any] = {
                    "operationId": _build_operation_id(
                        method,
                        route.name,
                        oa_path,
                        route.handler,
                        used_op_ids,
                        explicit=meta.operation_id,
                        several_methods=len(methods) > 1,
                    ),
                }
                summary = meta.summary if meta.summary is not None else doc_summary
                description = meta.description if meta.description is not None else doc_desc
                if summary:
                    op["summary"] = summary
                if description:
                    op["description"] = description
                tags = meta.tags
                if tags is None:
                    tags = _default_tags(route.name, variant_segments)
                if tags:
                    op["tags"] = list(tags)
                if meta.deprecated:
                    op["deprecated"] = True
                if meta.security is not None:
                    op["security"] = [
                        {k: list(v) for k, v in item.items()} for item in meta.security
                    ]
                elif mw_hints.auth_schemes:
                    op["security"] = [
                        {name: list(mw_hints.token_scopes) if name == BEARER_SCHEME else []}
                        for name in mw_hints.auth_schemes
                    ]
                    used_schemes.update(mw_hints.auth_schemes)
                if all_params:
                    op["parameters"] = [dict(p) for p in all_params]

                body_spec = meta.request_body
                if body_spec is None and method in _BODY_METHODS:
                    body_spec = inferred_body
                if body_spec is not None:
                    op["requestBody"] = _request_body(body_spec, meta, registry)

                op_errors = set(errors)
                if path_params:
                    op_errors.add(404)
                if body_spec is not None and method in _BODY_METHODS:
                    op_errors.add(422)
                op["responses"] = build_responses(
                    meta,
                    inferred_return,
                    facts.returned,
                    facts.unknown_return,
                    op_errors,
                    registry,
                    known_error_shape=known_error_shape,
                )
                if facts.chat:
                    _describe_stream(op["responses"])
                path_item[m_lower] = op

    info: dict[str, Any] = {
        "title": cfg.title or app.config.app.name or "Karu API",
        "version": cfg.version or "1.0.0",
    }
    if cfg.description:
        info["description"] = cfg.description

    doc: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": info,
    }
    servers = _format_servers(cfg)
    if not servers and (default_url := app.config.app.url.strip().rstrip("/")):
        servers = [{"url": default_url}]
    if servers:
        doc["servers"] = servers
    if cfg.tags:
        doc["tags"] = [dict(tag) for tag in cfg.tags]
    doc["paths"] = _sorted_paths(paths_map)

    components = _build_components(app, cfg, registry, used_schemes)
    if components:
        doc["components"] = components

    return doc
