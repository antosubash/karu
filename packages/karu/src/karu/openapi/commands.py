"""Built-in `openapi:export` console command."""

from __future__ import annotations

import json as stdlib_json
from dataclasses import replace
from pathlib import Path

import click

from karu._internal.json import decode_json, encode_client_json
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.openapi.config import OpenAPIConfig
from karu.openapi.generator import generate_openapi

__all__ = ["OpenAPIExportCommand"]


class OpenAPIExportCommand:
    """Export the application's OpenAPI 3.1.0 schema as formatted JSON."""

    name = "openapi:export"
    with_startup_hooks = False
    description = "Export the application's OpenAPI 3.1 schema as JSON."
    params = (
        ValueOption(
            ["-o", "--output"],
            type=click.Path(dir_okay=False, path_type=Path),
            help="File to write, instead of printing the schema.",
        ),
        ValueOption(["--title"], help="Title of the API, instead of the configured one."),
        ValueOption(["--version"], help="Version of the API, instead of the configured one."),
    )

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("openapi:export requires an application instance.")
            return 1

        base_cfg = getattr(getattr(c.app, "options", None), "openapi", None)
        cfg = base_cfg if isinstance(base_cfg, OpenAPIConfig) else OpenAPIConfig()

        title = c.params["title"]
        version = c.params["version"]
        if title is not None:
            cfg = replace(cfg, title=title)
        if version is not None:
            cfg = replace(cfg, version=version)

        spec = generate_openapi(c.app, config=cfg)
        # Round-trip through Karu's encoder for fail-closed secret refusal and
        # Decimal/datetime/UUID normalization before pretty-printing with indent=2.
        normalized = decode_json(encode_client_json(spec))
        rendered = stdlib_json.dumps(normalized, indent=2) + "\n"

        out_path: Path | None = c.params["output"]
        if out_path is not None:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(rendered, encoding="utf-8")
            c.info(f"OpenAPI schema written to {out_path}")
            return 0

        c.echo_raw(rendered)
        return 0
