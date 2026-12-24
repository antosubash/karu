"""Self-contained Swagger UI and Scalar API Reference HTML renderers and route mounting."""

from __future__ import annotations

import html as html_lib
from typing import TYPE_CHECKING

from karu._internal.json import html_safe_json_dumps
from karu._internal.routepattern import normalize_uri
from karu.openapi.config import OpenAPIConfig
from karu.openapi.generator import generate_openapi
from karu.web.request import Request
from karu.web.response import Response, html, json_response

if TYPE_CHECKING:
    from karu.routing.router import Router

__all__ = ["mount_openapi_routes", "render_scalar_ui", "render_swagger_ui"]

_SWAGGER_CSS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css"
_SWAGGER_JS_URL = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"
_SCALAR_JS_URL = "https://cdn.jsdelivr.net/npm/@scalar/api-reference"


def render_swagger_ui(*, title: str, spec_url: str) -> str:
    """Render a self-contained Swagger UI HTML page pointing at ``spec_url``."""
    safe_title = html_lib.escape(title, quote=True)
    safe_spec_url = html_safe_json_dumps(spec_url)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{safe_title} - Swagger UI</title>\n"
        f'  <link rel="stylesheet" href="{_SWAGGER_CSS_URL}">\n'
        "</head>\n"
        "<body>\n"
        '  <div id="swagger-ui"></div>\n'
        f'  <script src="{_SWAGGER_JS_URL}"></script>\n'
        "  <script>\n"
        "    window.onload = function () {\n"
        "      window.ui = SwaggerUIBundle({\n"
        f"        url: {safe_spec_url},\n"
        '        dom_id: "#swagger-ui",\n'
        "        deepLinking: true,\n"
        "        presets: [SwaggerUIBundle.presets.apis],\n"
        '        layout: "BaseLayout"\n'
        "      });\n"
        "    };\n"
        "  </script>\n"
        "</body>\n"
        "</html>\n"
    )


def render_scalar_ui(*, title: str, spec_url: str) -> str:
    """Render a self-contained Scalar API Reference HTML page pointing at ``spec_url``."""
    safe_title = html_lib.escape(title, quote=True)
    safe_attr_url = html_lib.escape(spec_url, quote=True)
    safe_config = html_safe_json_dumps({"spec": {"url": spec_url}})
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"  <title>{safe_title} - API Reference</title>\n"
        "</head>\n"
        "<body>\n"
        f'  <script id="api-reference" data-url="{safe_attr_url}" '
        f'data-configuration="{html_lib.escape(safe_config, quote=True)}"></script>\n'
        f'  <script src="{_SCALAR_JS_URL}"></script>\n'
        "</body>\n"
        "</html>\n"
    )


def mount_openapi_routes(
    router: Router,
    config: OpenAPIConfig,
    *,
    app_name: str = "",
) -> None:
    """Mount OpenAPI JSON spec, Swagger UI, and Scalar UI routes on the bare stack."""
    if not config.enabled:
        return

    spec_path = normalize_uri(config.spec_path)
    page_title = config.title or app_name or "Karu API"

    async def _serve_spec(request: Request) -> Response:
        spec = generate_openapi(request.app, config=config)
        return json_response(spec, status=200)

    def _register(r: Router) -> None:
        r.get(spec_path, _serve_spec).openapi(include_in_schema=False)

        if config.swagger_path and config.swagger_path.strip():
            swagger_path = normalize_uri(config.swagger_path)
            swagger_html = render_swagger_ui(title=page_title, spec_url=spec_path)

            async def _serve_swagger(_req: Request) -> Response:
                return html(swagger_html, status=200)

            r.get(swagger_path, _serve_swagger).openapi(include_in_schema=False)

        if config.scalar_path and config.scalar_path.strip():
            scalar_path = normalize_uri(config.scalar_path)
            scalar_html = render_scalar_ui(title=page_title, spec_url=spec_path)

            async def _serve_scalar(_req: Request) -> Response:
                return html(scalar_html, status=200)

            r.get(scalar_path, _serve_scalar).openapi(include_in_schema=False)

    router.stack("bare").group(_register)
