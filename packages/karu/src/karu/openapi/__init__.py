"""OpenAPI 3.1.0 schema generation, route metadata, Swagger UI, and Scalar UI."""

from karu.openapi.commands import OpenAPIExportCommand
from karu.openapi.config import OpenAPIConfig, OpenAPIMeta
from karu.openapi.decorator import get_handler_openapi, openapi
from karu.openapi.generator import generate_openapi
from karu.openapi.ui import mount_openapi_routes, render_scalar_ui, render_swagger_ui

__all__ = [
    "OpenAPIConfig",
    "OpenAPIExportCommand",
    "OpenAPIMeta",
    "generate_openapi",
    "get_handler_openapi",
    "mount_openapi_routes",
    "openapi",
    "render_scalar_ui",
    "render_swagger_ui",
]
