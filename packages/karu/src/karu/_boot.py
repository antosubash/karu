"""Boot-time assembly and validation of what the app and its packages register."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from karu._internal.callables import call_with_accepted
from karu._internal.routepattern import WEBSOCKET_METHOD
from karu.broadcast.auth import authorize_channel
from karu.config.models import Config, CORSConfig
from karu.log.logger import LogHandler
from karu.middleware.base import MiddlewareStack, MiddlewareStacks
from karu.middleware.cors import HandleCORS
from karu.middleware.input import ConvertEmptyStrings, TrimStrings
from karu.middleware.security import SecurityHeaders, TrustHosts
from karu.middleware.spoofing import SpoofMethods
from karu.options import Options
from karu.package import Registrar
from karu.routing.matcher import CompiledRouter, validate_routes
from karu.routing.router import Router
from karu.web.errors import Errors, combine_error_renderers, combine_error_reporters

if TYPE_CHECKING:
    from karu.pwa.session import MountedPwa
    from karu.routing.group import Route

_LIVE_ASSETS = Path(__file__).parent / "broadcast" / "assets"

__all__ = [
    "build_middleware_stacks",
    "merge_errors",
    "normalize_log_handlers",
    "register_and_validate_routes",
    "resolve_metrics_config",
    "resolve_openapi_config",
    "validate_asgi_middleware",
    "validate_commands_and_services",
    "validate_features",
    "validate_jobs_and_schedule",
    "validate_migrations_and_listeners",
    "validate_seeders",
    "validate_settings",
    "wrap_asgi_middleware",
]


def normalize_log_handlers(
    raw: LogHandler | Sequence[LogHandler] | None,
) -> tuple[LogHandler, ...]:
    if raw is None:
        return ()
    return (raw,) if callable(raw) else tuple(raw)


def merge_errors(configs: Sequence[Errors], override: Errors | None) -> Errors | None:
    pkg_items = [c for c in configs if c is not None]
    items = [*pkg_items, override] if override is not None else pkg_items
    if not items:
        return None
    ignored: list[type[BaseException]] = []
    for cfg in items:
        for exc_type in cfg.ignore:
            if exc_type not in ignored:
                ignored.append(exc_type)
    reporters = [cfg.report for cfg in items if cfg.report is not None]
    renderers = [
        *([] if override is None or override.render is None else [override.render]),
        *(cfg.render for cfg in pkg_items if cfg.render is not None),
    ]
    return Errors(
        ignore=tuple(ignored),
        report=combine_error_reporters(reporters),
        render=combine_error_renderers(renderers),
    )


def _build_cors(options: Options, cfg: Config) -> HandleCORS:
    if isinstance(options.cors, HandleCORS):
        return options.cors
    c = options.cors if isinstance(options.cors, CORSConfig) else cfg.cors
    prefix = options.routes.api_prefix.strip("/")
    paths = (f"{prefix}/*",) if prefix else ("*",)
    return HandleCORS(
        paths=paths,
        allowed_origins=c.allowed_origins,
        allowed_origin_patterns=c.allowed_origin_patterns,
        allowed_methods=c.allowed_methods,
        allowed_headers=c.allowed_headers,
        exposed_headers=c.exposed_headers,
        allow_credentials=c.allow_credentials,
        max_age=c.max_age,
    )


def _validate_cors_items(items: Sequence[Any], errors: list[Exception]) -> None:
    for mw in items:
        if isinstance(mw, HandleCORS):
            try:
                mw.validate()
            except ValueError as exc:
                errors.append(exc)


def build_middleware_stacks(
    options: Options, cfg: Config, registrar: Registrar, errors: list[Exception]
) -> MiddlewareStacks:
    stacks = MiddlewareStacks(
        global_=MiddlewareStack(
            (
                TrustHosts(app_url=cfg.app.url, env=cfg.app.env),
                _build_cors(options, cfg),
                SecurityHeaders(),
                SpoofMethods(),
                TrimStrings(),
                ConvertEmptyStrings(),
            )
        ),
    )
    hooks = [*registrar.middleware_hooks]
    if options.middleware is not None:
        hooks.append(options.middleware)
    for hook in hooks:
        try:
            call_with_accepted(hook, stacks, cfg)
        except Exception as exc:
            errors.append(exc)
    for stack in (stacks.global_, stacks.web, stacks.api, stacks.bare, stacks.reverb):
        _validate_cors_items(stack.items(), errors)
    return stacks


def _is_base_http_middleware(cls: Any) -> bool:
    if not isinstance(cls, type):
        return False
    return any(
        base.__name__ == "BaseHTTPMiddleware" and base.__module__.startswith("starlette.middleware")
        for base in cls.__mro__
    )


def validate_asgi_middleware(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> tuple[Any, ...]:
    """Normalize and validate pure-ASGI middleware descriptors (rejecting BaseHTTPMiddleware)."""
    import inspect

    from starlette.middleware import Middleware as StarletteMiddleware

    entries = (*registrar.asgi_middleware_items, *options.asgi_middleware)
    normalized: list[Any] = []
    for entry in entries:
        spec = entry if isinstance(entry, StarletteMiddleware) else StarletteMiddleware(entry)
        cls = spec.cls
        if _is_base_http_middleware(cls):
            name = getattr(cls, "__qualname__", cls)
            errors.append(
                TypeError(
                    f"ASGI middleware {name} inherits from BaseHTTPMiddleware, "
                    "which breaks streaming and ContextVar isolation. Use a Karu Middleware or a "
                    "pure-ASGI middleware instead."
                )
            )
            continue
        if not callable(cls):
            errors.append(
                TypeError(f"Expected callable ASGI middleware, got {type(cls).__name__}.")
            )
            continue
        try:
            inspect.signature(cls).bind(None, *spec.args, **spec.kwargs)
        except (TypeError, ValueError) as exc:
            name = getattr(cls, "__qualname__", cls)
            errors.append(TypeError(f"Invalid arguments for ASGI middleware {name!r}: {exc}"))
            continue
        normalized.append(spec)
    return tuple(normalized)


def wrap_asgi_middleware(kernel: Any, specs: Sequence[Any]) -> Any:
    """Wrap an ASGI kernel with validated pure-ASGI middleware (first entry runs outermost)."""
    asgi_app = kernel
    for spec in reversed(specs):
        asgi_app = spec.cls(asgi_app, *spec.args, **spec.kwargs)
    return asgi_app


def resolve_metrics_config(opts: Any, cfg: Any) -> Any:
    """Resolve effective MetricsConfig: explicit Options.metrics wins over METRICS_* env vars."""
    if opts.metrics is not None:
        return opts.metrics if opts.metrics.enabled else None
    mcfg = cfg.metrics
    if not mcfg.enabled:
        return None
    from karu.metrics.config import MetricsConfig

    raw_token = mcfg.auth_token.get_secret_value()
    return MetricsConfig(
        path=mcfg.path,
        enabled=True,
        auth_token=mcfg.auth_token if raw_token != "" else None,
    )


def resolve_openapi_config(opts: Any, cfg: Any) -> Any:
    """Resolve effective OpenAPIConfig: explicit Options.openapi wins over OPENAPI_* env vars."""
    from karu.openapi.config import configured_openapi

    resolved = configured_openapi(opts, cfg)
    return resolved if resolved.enabled else None


def _mount_pwa(
    router: Router,
    options: Options,
    cfg: Config,
    registrar: Registrar,
    errors: list[Exception],
    stacks: MiddlewareStacks,
    own_routes: Sequence[Route],
) -> MountedPwa | None:
    if options.pwa is None:
        return None
    from karu.pwa.runtime import ASSET_NAMESPACE, ASSETS_DIR, mount_pwa_routes, resolve_pwa
    from karu.pwa.session import MountedPwa, find_page_session

    try:
        pwa = resolve_pwa(options, cfg)
    except (TypeError, ValueError) as exc:
        errors.append(exc)
        return None
    if pwa is None:
        return None
    registrar.vendor_assets(ASSET_NAMESPACE, ASSETS_DIR)
    session = find_page_session((*own_routes, *router.routes), stacks, cfg.session)
    mount_pwa_routes(router, pwa, session)
    return MountedPwa(pwa, session)


def register_and_validate_routes(
    options: Options,
    cfg: Config,
    registrar: Registrar,
    errors: list[Exception],
    stacks: MiddlewareStacks,
) -> tuple[CompiledRouter, MountedPwa | None]:
    router = Router(stack="web")
    api_hooks = [*registrar.api_hooks, *((options.routes.api,) if options.routes.api else ())]
    bare_hooks = [*registrar.bare_hooks, *((options.routes.bare,) if options.routes.bare else ())]

    of_packages = 0
    for hook in (*registrar.web_hooks, options.routes.web):
        if hook is options.routes.web:
            of_packages = len(router.routes)
        try:
            if hook is not None:
                call_with_accepted(hook, router, cfg)
        except Exception as exc:
            errors.append(exc)
    own_routes = router.routes[of_packages:]
    api_prefix = options.routes.api_prefix.strip()
    for hook in api_hooks:
        try:
            group = router.stack("api")._implicit().json_only(True)
            if api_prefix and api_prefix != "/":
                group = group.prefix(api_prefix)
            group.group(lambda r, _h=hook: call_with_accepted(_h, r, cfg))
        except Exception as exc:
            errors.append(exc)
    for hook in bare_hooks:
        try:
            bare = router.stack("bare")._implicit()
            bare.group(lambda r, _h=hook: call_with_accepted(_h, r, cfg))
        except Exception as exc:
            errors.append(exc)

    pwa = _mount_pwa(router, options, cfg, registrar, errors, stacks, own_routes)
    if any(
        WEBSOCKET_METHOD in route.methods or route.handler is authorize_channel
        for route in router.routes
    ):
        registrar.vendor_assets("karu-live", _LIVE_ASSETS)  # the client for its channels
    if registrar.vendor_asset_dirs:

        async def _serve_vendor_asset(request: Any) -> Any:
            request.same_for_everyone()
            return request.app.vendor_assets.serve_response(
                request.path_value("ns"),
                request.path_value("path"),
                version=request.query_params.get("v", ""),
            )

        router.stack("bare").group(
            lambda r: r.get("/vendor/{ns}/{path:path}", _serve_vendor_asset).openapi(
                include_in_schema=False
            )
        )

    try:
        openapi_cfg = resolve_openapi_config(options, cfg)
    except ValueError as exc:
        errors.append(exc)
        openapi_cfg = None
    if openapi_cfg is not None:
        from karu.openapi.ui import mount_openapi_routes

        mount_openapi_routes(router, openapi_cfg, app_name=cfg.app.name)

    try:
        metrics_cfg = resolve_metrics_config(options, cfg)
    except ValueError as exc:
        errors.append(exc)
        metrics_cfg = None
    if metrics_cfg is not None:
        from karu.metrics.collectors import mount_metrics_route

        mount_metrics_route(router, metrics_cfg)

    compiled, route_errors = validate_routes(
        router.routes, health_path=options.routes.health, ready_path=options.routes.ready
    )
    errors.extend(route_errors)
    compiled_router = CompiledRouter(compiled, fallback=router._fallback)
    if pwa is not None and pwa.pwa.push is not None:
        from karu.pwa.runtime import check_push_key, check_push_route

        errors.extend(check_push_key(cfg))
        errors.extend(check_push_route(pwa.pwa.push, compiled_router.routes))
    unknown_views = {route.error_views for route in compiled_router.routes} - {""}
    for namespace in sorted(unknown_views - registrar.view_namespaces.keys()):
        errors.append(
            ValueError(
                f"error_views({namespace!r}) names no view namespace: add its folder with "
                f"r.views({namespace!r}, path)."
            )
        )
    for route in compiled_router.routes:
        _validate_cors_items(route.middleware, errors)
    if compiled_router.fallback is not None:
        _validate_cors_items(compiled_router.fallback.middleware, errors)
    fallback = compiled_router.fallback_handler
    if isinstance(fallback, HandleCORS):
        _validate_cors_items((fallback,), errors)
    fallback_mw = getattr(fallback, "middleware", ())
    if isinstance(fallback_mw, (list, tuple)):
        _validate_cors_items(fallback_mw, errors)
    return compiled_router, pwa


def _check_unique_names(items: Sequence[Any], label: str, errors: list[Exception]) -> None:
    seen: set[str] = set()
    dup_prefix = label if label.startswith("CLI") else label.lower()
    for item in items:
        name = getattr(item, "name", "")
        if not name or not isinstance(name, str):
            errors.append(ValueError(f"{label} {item!r} must define a non-empty string name."))
        elif name in seen:
            errors.append(ValueError(f"Duplicate {dup_prefix} name: {name!r}."))
        else:
            seen.add(name)


def validate_commands_and_services(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> tuple[tuple[Any, ...], dict[type[Any], Any]]:
    from karu.console._click import check_params

    all_commands = (*registrar.command_items, *options.commands)
    _check_unique_names(all_commands, "CLI command", errors)
    for command in all_commands:
        try:
            check_params(command)
        except ValueError as exc:
            errors.append(exc)
    services_map: dict[type[Any], Any] = {}
    for svc in (*registrar.service_items, *options.services):
        svc_type = type(svc)
        if svc_type in services_map:
            errors.append(
                ValueError(f"Duplicate service type registered: {svc_type.__qualname__}.")
            )
        else:
            services_map[svc_type] = svc
    for cls, instance in registrar.builders.items():
        services_map.setdefault(cls, instance)
    return all_commands, services_map


def validate_migrations_and_listeners(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> tuple[tuple[Any, ...], tuple[Any, ...], tuple[Any, ...]]:
    from karu.event.dispatcher import ListenerRegistration, queued_listener_name

    all_migrations = (*registrar.migration_items, *options.migrations)
    _check_unique_names(all_migrations, "Migration", errors)
    normalized: list[ListenerRegistration] = []
    seen_queued: set[str] = set()
    for item in (*registrar.listener_items, *options.listeners):
        if isinstance(item, ListenerRegistration):
            reg = item
        elif isinstance(item, tuple) and len(item) == 2:
            reg = ListenerRegistration(item[0], item[1], after_commit=False)
        elif isinstance(item, tuple) and len(item) == 3:
            reg = ListenerRegistration(item[0], item[1], after_commit=bool(item[2]))
        else:
            errors.append(ValueError(f"Invalid event listener registration: {item!r}."))
            continue
        if reg.queued:
            qname = queued_listener_name(reg)
            if qname in seen_queued:
                errors.append(ValueError(f"Duplicate queued listener name: {qname!r}."))
                continue
            seen_queued.add(qname)
        normalized.append(reg)
    return (
        all_migrations,
        tuple(normalized),
        (*registrar.query_listener_items, *options.query_listeners),
    )


def validate_seeders(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> tuple[Any, ...]:
    all_seeders = (*registrar.seeder_items, *options.seeders)
    _check_unique_names(all_seeders, "Seeder", errors)
    return all_seeders


def validate_jobs_and_schedule(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> tuple[tuple[Any, ...], tuple[Any, ...], MappingProxyType[str, Any]]:
    from karu.queue.job import job_name_of

    all_jobs = (*registrar.job_items, *options.jobs)
    seen_jobs: set[str] = set()
    for item in all_jobs:
        if not isinstance(item, type) and not callable(item):
            errors.append(TypeError(f"Job registration must be a class or callable, got {item!r}."))
            continue
        name = job_name_of(item)
        if name in seen_jobs:
            errors.append(ValueError(f"Duplicate job name: {name!r}."))
        else:
            seen_jobs.add(name)
    all_ticks = (*registrar.tick_items, *options.ticks)
    _check_unique_names(all_ticks, "Tick", errors)
    queue_conns: dict[str, Any] = dict(registrar.queue_connection_items)
    queue_conns.update(options.queue_connections)
    all_workflows = (*registrar.workflow_items, *(options.workflows or ()))
    if all_workflows:
        from karu.workflow.types import validate_workflow_class, workflow_name_of

        seen_workflows: dict[str, type[Any]] = {}
        for wf_cls in all_workflows:
            try:
                validate_workflow_class(wf_cls)
            except TypeError as exc:
                errors.append(exc)
                continue
            wf_name = workflow_name_of(wf_cls)
            existing_wf = seen_workflows.get(wf_name)
            if existing_wf is not None and existing_wf is not wf_cls:
                errors.append(ValueError(f"Duplicate workflow name: {wf_name!r}."))
            else:
                seen_workflows[wf_name] = wf_cls
    return all_jobs, all_ticks, MappingProxyType(queue_conns)


def validate_features(
    options: Options, registrar: Registrar, errors: list[Exception]
) -> dict[str, Any]:
    """Validate and merge package-registered and Options-declared feature flags."""
    from karu.feature.types import register_feature_definition

    merged: dict[str, Any] = dict(registrar.feature_items)
    if options.features is None:
        return merged
    for raw_name, resolver in options.features.items():
        register_feature_definition(merged, raw_name, resolver, errors)
    return merged


def validate_settings(
    options: Options, cfg: Config, registrar: Registrar, errors: list[Exception]
) -> dict[str, Any]:
    """Validate and merge built-in, package-registered, and Options-declared runtime settings."""
    from karu.settings.builtin import builtin_settings
    from karu.settings.types import register_setting_definition

    merged: dict[str, Any] = {s.key: s for s in builtin_settings(cfg)}
    for setting in registrar.setting_items.values():
        register_setting_definition(merged, setting, errors, allow_overwrite=False)
    for setting in options.settings:
        register_setting_definition(merged, setting, errors, allow_overwrite=True)
    return merged
