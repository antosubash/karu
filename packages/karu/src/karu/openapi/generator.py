"""OpenAPI 3.1.0 document generator from a compiled Karu App."""

from __future__ import annotations

import inspect
import re
import warnings
from collections.abc import Collection, Mapping
from typing import Any, Union, get_args, get_type_hints

from starlette.datastructures import UploadFile

from karu._internal.annotations import declared_fields, iter_types, union_choices, unwrap
from karu._internal.routepattern import WEBSOCKET_METHOD, Segment, normalize_uri
from karu.openapi.config import OpenAPIConfig, OpenAPIMeta, configured_openapi, merge_meta
from karu.openapi.decorator import get_handler_openapi
from karu.openapi.introspect import (
    BEARER_SCHEME,
    InferredValidation,
    infer_handler_validation,
    inspect_route_middleware,
)
from karu.openapi.schema import SchemaRegistry, is_schema_candidate, path_param_schema
from karu.web.request import Request
from karu.web.response import Response, status_phrase

__all__ = ["generate_openapi"]

_IGNORED_METHODS = frozenset({"HEAD", "OPTIONS", WEBSOCKET_METHOD})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_METHOD_ORDER: tuple[str, ...] = ("get", "post", "put", "patch", "delete", "trace")
_RESPONSE_KEYS = frozenset({"description", "content", "headers", "$ref"})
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
) -> str:
    if explicit:
        base = explicit
    elif route_name:
        slug = _SLUG_RE.sub("_", route_name).strip("_")
        base = f"{method.lower()}_{slug}" if slug else method.lower()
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


def _describe_response(code: str, model: Any, registry: SchemaRegistry) -> dict[str, Any]:
    out: dict[str, Any] = {
        "description": status_phrase(int(code)) if code.isdigit() else "Response"
    }
    if model is not None:
        schema = registry.schema_for(model, "serialization")
        out["content"] = {"application/json": {"schema": schema}}
    return out


def _build_responses(
    meta: OpenAPIMeta,
    inferred_return: Any,
    registry: SchemaRegistry,
) -> dict[str, dict[str, Any]]:
    responses: dict[str, dict[str, Any]] = {}
    for raw_code, spec in (meta.responses or {}).items():
        code = str(raw_code)
        if isinstance(spec, Mapping) and not _RESPONSE_KEYS.isdisjoint(spec):
            responses[code] = {**_describe_response(code, None, registry), **spec}
        else:
            responses[code] = _describe_response(code, spec, registry)

    model = meta.response if meta.response is not None else inferred_return
    code = str(meta.response_status or 200)
    if code not in responses and (model is not None or meta.response_status is not None):
        responses[code] = _describe_response(code, model, registry)
    return responses or {"200": {"description": "Successful Response"}}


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


def generate_openapi(app: Any, config: OpenAPIConfig | None = None) -> dict[str, Any]:
    """Generate a deterministic OpenAPI 3.1.0 document dict from a Karu App."""
    cfg = config or configured_openapi(app.options, app.config)
    registry = SchemaRegistry()
    excluded = _excluded_paths(app)
    used_op_ids: set[str] = set()
    used_schemes: set[str] = set()
    paths_map: dict[str, dict[str, dict[str, Any]]] = {}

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

        needs_inferred_body = meta.request_body is None and any(m in _BODY_METHODS for m in methods)
        inferred_body = (
            _infer_request_body_type(route.handler, hints, path_param_names)
            if needs_inferred_body
            else None
        )
        need_ast = meta.query is None or (needs_inferred_body and inferred_body is None)
        ast_validation = (
            infer_handler_validation(route.handler) if need_ast else InferredValidation()
        )
        if needs_inferred_body and inferred_body is None:
            inferred_body = ast_validation.body

        effective_query = meta.query if meta.query is not None else ast_validation.query
        query_params = registry.query_parameters_for(effective_query)

        inferred_return = _infer_return_type(hints)
        responses = _build_responses(meta, inferred_return, registry)
        if mw_hints.auth_schemes and "401" not in responses:
            responses["401"] = {"description": status_phrase(401)}
        if mw_hints.throttled and "429" not in responses:
            responses["429"] = {"description": status_phrase(429)}
        if (mw_hints.precognitive or ast_validation.query is not None) and "422" not in responses:
            responses["422"] = {"description": status_phrase(422)}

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
                    ),
                }
                summary = meta.summary if meta.summary is not None else doc_summary
                description = meta.description if meta.description is not None else doc_desc
                if summary:
                    op["summary"] = summary
                if description:
                    op["description"] = description
                if meta.tags:
                    op["tags"] = list(meta.tags)
                if meta.deprecated:
                    op["deprecated"] = True
                if meta.security is not None:
                    op["security"] = [
                        {k: list(v) for k, v in item.items()} for item in meta.security
                    ]
                elif mw_hints.auth_schemes:
                    op["security"] = [{name: []} for name in mw_hints.auth_schemes]
                    used_schemes.update(mw_hints.auth_schemes)
                if all_params:
                    op["parameters"] = [dict(p) for p in all_params]

                body_spec = meta.request_body
                if body_spec is None and method in _BODY_METHODS:
                    body_spec = inferred_body
                if body_spec is not None:
                    op["requestBody"] = _request_body(body_spec, meta, registry)

                op_responses = {code: dict(val) for code, val in responses.items()}
                if (
                    method in _BODY_METHODS
                    and inferred_body is not None
                    and "422" not in op_responses
                ):
                    op_responses["422"] = {"description": status_phrase(422)}
                op["responses"] = dict(sorted(op_responses.items()))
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
    if servers:
        doc["servers"] = servers
    if cfg.tags:
        doc["tags"] = [dict(tag) for tag in cfg.tags]
    doc["paths"] = _sorted_paths(paths_map)

    components = _build_components(app, cfg, registry, used_schemes)
    if components:
        doc["components"] = components

    return doc
