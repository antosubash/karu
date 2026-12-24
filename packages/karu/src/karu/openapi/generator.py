"""OpenAPI 3.1.0 document generator from a compiled Karu App."""

from __future__ import annotations

import inspect
import re
import warnings
from collections.abc import Mapping
from typing import Any, get_type_hints

from starlette.datastructures import UploadFile

from karu._internal.routepattern import WEBSOCKET_METHOD, Segment, normalize_uri
from karu.openapi.config import OpenAPIConfig, OpenAPIMeta, merge_meta
from karu.openapi.decorator import get_handler_openapi
from karu.openapi.introspect import (
    BEARER_SCHEME,
    InferredValidation,
    infer_handler_validation,
    inspect_route_middleware,
)
from karu.openapi.schema import SchemaRegistry, is_schema_candidate, path_param_schema
from karu.validation._typed import declared_fields, iter_types
from karu.web.request import Request
from karu.web.response import Response, status_phrase

__all__ = ["generate_openapi", "resolve_config"]

_IGNORED_METHODS = frozenset({"HEAD", "OPTIONS", WEBSOCKET_METHOD})
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})
_METHOD_ORDER: tuple[str, ...] = ("get", "post", "put", "patch", "delete", "trace")
_SLUG_RE = re.compile(r"[^A-Za-z0-9_]+")


def _safe_type_hints(handler: Any) -> dict[str, Any]:
    target = handler
    try:
        target = inspect.unwrap(handler)
    except Exception:
        target = handler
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
    if ret is None or _is_response_type(ret):
        return None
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


def _build_responses(
    meta: OpenAPIMeta,
    inferred_return: Any,
    registry: SchemaRegistry,
) -> dict[str, dict[str, Any]]:
    responses: dict[str, dict[str, Any]] = {}
    if meta.responses:
        for raw_code, spec in meta.responses.items():
            code = str(raw_code)
            desc = status_phrase(int(code)) if code.isdigit() else "Response"
            if isinstance(spec, Mapping) and (
                "description" in spec or "content" in spec or "headers" in spec or "$ref" in spec
            ):
                entry = dict(spec)
                entry.setdefault("description", desc)
                responses[code] = entry
            elif spec is None:
                responses[code] = {"description": desc}
            else:
                responses[code] = {
                    "description": desc,
                    "content": {
                        "application/json": {"schema": registry.schema_for(spec, "serialization")}
                    },
                }

    primary_model = meta.response if meta.response is not None else inferred_return
    primary_code = str(meta.response_status or 200)
    if primary_model is not None and primary_code not in responses:
        desc = status_phrase(int(primary_code)) if primary_code.isdigit() else "Successful Response"
        responses[primary_code] = {
            "description": desc,
            "content": {
                "application/json": {"schema": registry.schema_for(primary_model, "serialization")}
            },
        }
    elif meta.response_status is not None and primary_code not in responses:
        desc = status_phrase(int(primary_code)) if primary_code.isdigit() else "Successful Response"
        responses[primary_code] = {"description": desc}
    if not responses:
        responses["200"] = {"description": "Successful Response"}
    return {code: responses[code] for code in sorted(responses)}


def _excluded_paths(app: Any) -> set[str]:
    excluded: set[str] = set()
    routes_opts = getattr(getattr(app, "options", None), "routes", None)
    for raw in (
        getattr(routes_opts, "health", None),
        getattr(routes_opts, "ready", None),
    ):
        if isinstance(raw, str) and raw.strip():
            excluded.add(normalize_uri(raw))
    return excluded


def resolve_config(app: Any, config: OpenAPIConfig | None) -> OpenAPIConfig:
    if config is not None:
        return config
    from karu._boot_v020 import resolve_openapi_config

    options, env = getattr(app, "options", None), getattr(app, "config", None)
    resolved = resolve_openapi_config(options, env) if options and env else None
    return resolved or OpenAPIConfig()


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


def generate_openapi(app: Any, config: OpenAPIConfig | None = None) -> dict[str, Any]:
    """Generate a deterministic OpenAPI 3.1.0 document dict from a Karu App."""
    cfg = resolve_config(app, config)
    registry = SchemaRegistry()
    excluded = _excluded_paths(app)
    used_op_ids: set[str] = set()
    used_schemes: set[str] = set()
    paths_map: dict[str, dict[str, dict[str, Any]]] = {}

    router = getattr(app, "_router", None)
    routes = getattr(router, "routes", ()) if router is not None else ()

    for route in routes:
        handler_meta = get_handler_openapi(route.handler)
        route_meta = getattr(route, "openapi", None)
        has_explicit_meta = handler_meta is not None or route_meta is not None
        meta = merge_meta(handler_meta, route_meta)

        if meta.include_in_schema is False:
            continue
        if not cfg.include_unannotated and not has_explicit_meta:
            continue

        methods = [m for m in route.methods if m not in _IGNORED_METHODS]
        if not methods:
            continue

        variants: tuple[tuple[Segment, ...], ...] = getattr(route, "variants", ()) or (
            route.pattern.segments,
        )
        hints = _safe_type_hints(route.handler)
        if meta.summary is None or meta.description is None:
            doc_summary, doc_desc = _docstring_summary_and_desc(route.handler)
        else:
            doc_summary, doc_desc = None, None
        param_types: Mapping[str, str] = getattr(route, "param_types", {})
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
        if mw_hints.auth_scheme and "401" not in responses:
            responses["401"] = {"description": status_phrase(401)}
        if mw_hints.throttled and "429" not in responses:
            responses["429"] = {"description": status_phrase(429)}
        if (mw_hints.precognitive or ast_validation.query is not None) and "422" not in responses:
            responses["422"] = {"description": status_phrase(422)}
        responses = {code: responses[code] for code in sorted(responses)}

        for variant_segments in variants:
            oa_path = _openapi_path(variant_segments)
            if oa_path in excluded:
                continue

            path_params: list[dict[str, Any]] = []
            for seg in variant_segments:
                if seg.kind == "static":
                    continue
                ptype = param_types.get(seg.value) or getattr(seg, "param_type", None)
                path_params.append(
                    {
                        "name": seg.value,
                        "in": "path",
                        "required": True,
                        "schema": path_param_schema(seg.value, ptype, hints),
                    }
                )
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
                elif mw_hints.auth_scheme:
                    op["security"] = [{mw_hints.auth_scheme: []}]
                    used_schemes.add(mw_hints.auth_scheme)
                if all_params:
                    op["parameters"] = [dict(p) for p in all_params]

                body_spec = meta.request_body
                if body_spec is None and method in _BODY_METHODS:
                    body_spec = inferred_body
                if body_spec is not None:
                    content_type = meta.request_content_type or (
                        "multipart/form-data" if _is_multipart(body_spec) else "application/json"
                    )
                    op["requestBody"] = {
                        "required": True,
                        "content": {content_type: {"schema": registry.schema_for(body_spec)}},
                    }

                op_responses = {code: dict(val) for code, val in responses.items()}
                if (
                    method in _BODY_METHODS
                    and inferred_body is not None
                    and "422" not in op_responses
                ):
                    op_responses["422"] = {"description": status_phrase(422)}
                    op_responses = {code: op_responses[code] for code in sorted(op_responses)}
                op["responses"] = op_responses
                path_item[m_lower] = op

    sorted_paths: dict[str, dict[str, dict[str, Any]]] = {}
    for path in sorted(paths_map):
        item = paths_map[path]
        ordered_methods = [m for m in _METHOD_ORDER if m in item] + sorted(
            m for m in item if m not in _METHOD_ORDER
        )
        sorted_paths[path] = {m: item[m] for m in ordered_methods}

    app_name = getattr(getattr(getattr(app, "config", None), "app", None), "name", "")
    info: dict[str, Any] = {
        "title": cfg.title or app_name or "Karu API",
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
    doc["paths"] = sorted_paths

    components: dict[str, Any] = {}
    schemas = registry.resolve()
    if schemas:
        components["schemas"] = schemas
    security_schemes: dict[str, dict[str, Any]] = (
        {name: dict(spec) for name, spec in cfg.security_schemes.items()}
        if cfg.security_schemes
        else {}
    )
    for name in used_schemes:
        security_schemes.setdefault(name, _security_scheme(app, name))
    if security_schemes:
        components["securitySchemes"] = {
            name: security_schemes[name] for name in sorted(security_schemes)
        }
    if components:
        doc["components"] = components

    return doc
