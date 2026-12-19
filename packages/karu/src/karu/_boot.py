"""Internal boot-time assembly and error-aggregating validation helpers for App."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from types import MappingProxyType
from typing import Any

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
from karu.web.errors import Errors

__all__ = [
    "build_middleware_stacks",
    "merge_errors",
    "normalize_log_handlers",
    "register_and_validate_routes",
    "validate_commands_and_services",
    "validate_migrations_and_listeners",
    "validate_seeders_and_morphs",
]


def invoke_hook(fn: Callable[..., Any], *args: Any) -> Any:
    try:
        param_count = len(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return fn(*args)
    return fn(*args[:param_count])


def normalize_log_handlers(
    raw: LogHandler | Sequence[LogHandler] | None,
) -> tuple[LogHandler, ...]:
    if raw is None:
        return ()
    if callable(raw):
        return (raw,)
    return tuple(raw)


def merge_errors(configs: Sequence[Errors], override: Errors | None) -> Errors | None:
    items = [c for c in configs if c is not None]
    if override is not None:
        items.append(override)
    if not items:
        return None
    ignored: list[type[BaseException]] = []
    report = None
    render = None
    for cfg in items:
        for exc_type in cfg.ignore:
            if exc_type not in ignored:
                ignored.append(exc_type)
        if cfg.report is not None:
            report = cfg.report
        if cfg.render is not None:
            render = cfg.render
    return Errors(ignore=tuple(ignored), report=report, render=render)


def _build_cors(options: Options, cfg: Config) -> HandleCORS:
    if isinstance(options.cors, HandleCORS):
        return options.cors
    cors_cfg = options.cors if isinstance(options.cors, CORSConfig) else cfg.cors
    prefix = options.routes.api_prefix.strip("/")
    paths = (f"{prefix}/*",) if prefix else ("*",)
    return HandleCORS(
        paths=paths,
        allowed_origins=cors_cfg.allowed_origins,
        allowed_origin_patterns=cors_cfg.allowed_origin_patterns,
        allowed_methods=cors_cfg.allowed_methods,
        allowed_headers=cors_cfg.allowed_headers,
        exposed_headers=cors_cfg.exposed_headers,
        allow_credentials=cors_cfg.allow_credentials,
        max_age=cors_cfg.max_age,
    )


def _validate_cors_items(items: Sequence[Any], errors: list[Exception]) -> None:
    for mw in items:
        if isinstance(mw, HandleCORS):
            try:
                mw.validate()
            except ValueError as exc:
                errors.append(exc)


def build_middleware_stacks(
    options: Options,
    cfg: Config,
    registrar: Registrar,
    errors: list[Exception],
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
            invoke_hook(hook, stacks, cfg)
        except Exception as exc:
            errors.append(exc)
    for stack in (stacks.global_, stacks.web, stacks.api, stacks.bare):
        _validate_cors_items(stack.items(), errors)
    return stacks


def register_and_validate_routes(
    options: Options,
    cfg: Config,
    registrar: Registrar,
    errors: list[Exception],
) -> CompiledRouter:
    router = Router(stack="web")
    web_hooks = [*registrar.web_hooks]
    if options.routes.web is not None:
        web_hooks.append(options.routes.web)
    api_hooks = [*registrar.api_hooks]
    if options.routes.api is not None:
        api_hooks.append(options.routes.api)
    bare_hooks = [*registrar.bare_hooks]
    if options.routes.bare is not None:
        bare_hooks.append(options.routes.bare)

    for hook in web_hooks:
        try:
            invoke_hook(hook, router, cfg)
        except Exception as exc:
            errors.append(exc)

    api_prefix = options.routes.api_prefix.strip()
    for hook in api_hooks:
        try:
            group = router.stack("api").json_only(True)
            if api_prefix and api_prefix != "/":
                group = group.prefix(api_prefix)
            group.group(lambda r, _h=hook: invoke_hook(_h, r, cfg))
        except Exception as exc:
            errors.append(exc)

    for hook in bare_hooks:
        try:
            router.stack("bare").group(lambda r, _h=hook: invoke_hook(_h, r, cfg))
        except Exception as exc:
            errors.append(exc)

    compiled, route_errors = validate_routes(router.routes, health_path=options.routes.health)
    errors.extend(route_errors)
    compiled_router = CompiledRouter(compiled, fallback=router._fallback)
    for route in compiled_router.routes:
        _validate_cors_items(route.middleware, errors)
    fallback = compiled_router.fallback_handler
    if isinstance(fallback, HandleCORS):
        _validate_cors_items((fallback,), errors)
    fallback_mw = getattr(fallback, "middleware", ())
    if isinstance(fallback_mw, (list, tuple)):
        _validate_cors_items(fallback_mw, errors)
    return compiled_router


def validate_commands_and_services(
    options: Options,
    registrar: Registrar,
    errors: list[Exception],
) -> tuple[tuple[Any, ...], dict[type[Any], Any]]:
    all_commands = (*registrar.command_items, *options.commands)
    seen_cmd_names: set[str] = set()
    for cmd in all_commands:
        name = getattr(cmd, "name", "")
        if not name or not isinstance(name, str):
            errors.append(ValueError(f"CLI command {cmd!r} must define a non-empty string name."))
            continue
        if name in seen_cmd_names:
            errors.append(ValueError(f"Duplicate CLI command name: {name!r}."))
        else:
            seen_cmd_names.add(name)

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
    options: Options,
    registrar: Registrar,
    errors: list[Exception],
) -> tuple[tuple[Any, ...], tuple[tuple[type[Any], Any, bool], ...], tuple[Any, ...]]:
    from karu.event.dispatcher import ListenerRegistration

    all_migrations = (*registrar.migration_items, *options.migrations)
    seen_mig_names: set[str] = set()
    for mig in all_migrations:
        name = getattr(mig, "name", "")
        if not name or not isinstance(name, str):
            errors.append(ValueError(f"Migration {mig!r} must define a non-empty string name."))
            continue
        if name in seen_mig_names:
            errors.append(ValueError(f"Duplicate migration name: {name!r}."))
        else:
            seen_mig_names.add(name)

    normalized_listeners: list[tuple[type[Any], Any, bool]] = []
    for item in (*registrar.listener_items, *options.listeners):
        if isinstance(item, ListenerRegistration):
            normalized_listeners.append((item.event_type, item.handler, item.after_commit))
        elif isinstance(item, tuple) and len(item) == 2:
            ev_type, handler = item
            normalized_listeners.append((ev_type, handler, False))
        elif isinstance(item, tuple) and len(item) == 3:
            ev_type, handler, after_commit = item
            normalized_listeners.append((ev_type, handler, bool(after_commit)))
        else:
            errors.append(ValueError(f"Invalid event listener registration: {item!r}."))

    query_listeners = (*registrar.query_listener_items, *options.query_listeners)
    return all_migrations, tuple(normalized_listeners), query_listeners


def validate_seeders_and_morphs(
    options: Options,
    registrar: Registrar,
    errors: list[Exception],
) -> tuple[tuple[Any, ...], MappingProxyType[str, type[Any]]]:
    all_seeders = (*registrar.seeder_items, *options.seeders)
    seen_seeder_names: set[str] = set()
    for item in all_seeders:
        name = getattr(item, "name", "")
        if not name or not isinstance(name, str):
            errors.append(ValueError(f"Seeder {item!r} must define a non-empty string name."))
        elif name in seen_seeder_names:
            errors.append(ValueError(f"Duplicate seeder name: {name!r}."))
        else:
            seen_seeder_names.add(name)

    morphs_map: dict[str, type[Any]] = {}
    reverse_map: dict[type[Any], str] = {}
    for alias, cls in (*registrar.morph_items.items(), *options.morphs.items()):
        if not alias or not isinstance(alias, str):
            errors.append(ValueError(f"Morph alias must be a non-empty string, got {alias!r}."))
            continue
        if not isinstance(cls, type):
            errors.append(ValueError(f"Morph target for {alias!r} must be a class, got {cls!r}."))
            continue
        existing_cls = morphs_map.get(alias)
        if existing_cls is not None and existing_cls is not cls:
            errors.append(
                ValueError(f"Conflicting morph alias {alias!r}: {existing_cls!r} vs {cls!r}.")
            )
            continue
        existing_alias = reverse_map.get(cls)
        if existing_alias is not None and existing_alias != alias:
            errors.append(
                ValueError(
                    f"Conflicting morph aliases for {cls!r}: {existing_alias!r} vs {alias!r}."
                )
            )
            continue
        morphs_map[alias] = cls
        reverse_map[cls] = alias
    return all_seeders, MappingProxyType(morphs_map)
