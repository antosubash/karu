"""Custom HTTP router, RESTful resource registration, and conflict-checked matcher."""

from karu.routing.matcher import (
    CompiledRoute,
    CompiledRouter,
    MatchResult,
    RouteTableEntry,
    compile_router,
    validate_routes,
)
from karu.routing.resource import register_resource, register_singleton, singularize
from karu.routing.router import Constraint, Handler, Route, RouteGroup, Router

__all__ = [
    "CompiledRoute",
    "CompiledRouter",
    "Constraint",
    "Handler",
    "MatchResult",
    "Route",
    "RouteGroup",
    "RouteTableEntry",
    "Router",
    "compile_router",
    "register_resource",
    "register_singleton",
    "singularize",
    "validate_routes",
]
