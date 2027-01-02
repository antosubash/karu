"""``make:handler`` code generator (JSON, Inertia/React, and Jinja/SSR handlers)."""

from __future__ import annotations

from pathlib import Path

import click

from karu._internal.fs import resolve_app_root
from karu.console._click import ValueOption
from karu.console.command import ConsoleContext
from karu.scaffold import _stubs
from karu.scaffold._common import app_kind
from karu.scaffold._make_base import SimpleMake, make_params, snake_case
from karu.strings.inflect import singular

__all__ = ["MakeHandlerCommand"]

# What a JSON handler can have: the router's verb, and whether the route names one record.
_JSON_ACTIONS = {
    "index": ("get", False),
    "store": ("post", False),
    "show": ("get", True),
    "update": ("put", True),
    "destroy": ("delete", True),
}


def _component(snake: str) -> str:
    """The folder of a resource's pages: ``blog_posts`` has ``BlogPosts/Index``."""
    return snake.title().replace("_", "")


class MakeHandlerCommand(SimpleMake):
    """Generate a resource handler, with its first page in an app that has pages."""

    name = "make:handler"
    description = "Create a resource handler module, and its index page, under app/handlers."
    params = make_params(
        ValueOption(
            ["--actions"],
            help=f"Actions of a JSON handler, e.g. index,show,store: {', '.join(_JSON_ACTIONS)}.",
        ),
        click.Option(
            ["--auth"],
            is_flag=True,
            help="Wrap the page in the signed-in app shell (layouts/app.html or AppShell).",
        ),
    )
    directory = "app/handlers"

    def _actions(self, c: ConsoleContext) -> list[str]:
        """The actions of ``--actions``, in the order of a resource's routes."""
        asked = {name.strip() for name in (c.params["actions"] or "index").split(",")}
        return [*(a for a in _JSON_ACTIONS if a in asked), *sorted(asked - set(_JSON_ACTIONS))]

    def refusal(self, c: ConsoleContext, name: str) -> str | None:
        snake = snake_case(name)
        if c.params["actions"] is not None:
            if unknown := [a for a in self._actions(c) if a not in _JSON_ACTIONS]:
                known = ", ".join(_JSON_ACTIONS)
                return f"Unknown action {unknown[0]!r}: use {known}."
            if self._page(c, snake) is not None:
                return "--actions writes a JSON handler: start its name with Api, e.g. ApiPosts."
        if c.params["auth"]:
            resources = resolve_app_root(c.app) / "resources"
            if snake.startswith("api_") or app_kind(resources.parent) not in {"react", "ssr"}:
                return "--auth applies to page handlers, not JSON handlers."
            kind = app_kind(resources.parent)
            if kind == "react" and not (resources / "js" / "components" / "AppShell.tsx").is_file():
                return (
                    "--auth needs resources/js/components/AppShell.tsx "
                    "(scaffolded with karu new --auth)."
                )
            if kind == "ssr" and not (resources / "views" / "layouts" / "app.html").is_file():
                return (
                    "--auth needs resources/views/layouts/app.html "
                    "(scaffolded with karu new --auth)."
                )
        return None

    def _page(self, c: ConsoleContext, snake: str) -> tuple[Path, str, str] | None:
        """The page's path, its stub and the handler stub; ``None`` for a JSON handler."""
        resources = resolve_app_root(c.app) / "resources"
        if snake.startswith("api_"):
            return None
        auth = bool(c.params.get("auth"))
        kind = app_kind(resources.parent)
        if kind == "react":
            page = resources / "js" / "pages" / _component(snake) / "Index.tsx"
            translated = (resources / "js" / "hooks" / "useI18n.ts").is_file()
            if auth:
                stub = _stubs.PAGE_AUTH if translated else _stubs.PAGE_AUTH_UNTRANSLATED
            else:
                stub = _stubs.PAGE if translated else _stubs.PAGE_UNTRANSLATED
            return page, stub, _stubs.HANDLER_PAGE
        if kind == "ssr":
            views = resources / "views"
            stub = _stubs.VIEW_AUTH if auth else _stubs.VIEW
            return views / "pages" / snake / "index.html", stub, _stubs.HANDLER_VIEW
        return None

    def render(self, c: ConsoleContext, name: str, snake: str) -> str:
        del name
        page = self._page(c, snake)
        slug = snake.removeprefix("api_").replace("_", "-")
        if page is None:
            return _stubs.json_handler(slug, self._actions(c))
        return page[2].format(
            slug=slug,
            routes="web",
            module=snake,
            page=_component(snake),
        )

    def companions(self, c: ConsoleContext, snake: str) -> tuple[tuple[Path, str], ...]:
        page = self._page(c, snake)
        if page is None:
            return ()
        path, stub, _ = page
        slug = snake.removeprefix("api_").replace("_", "-")
        return (
            (
                path,
                stub.format(
                    title=snake.replace("_", " ").capitalize(),
                    here=f"{slug}.index",
                ),
            ),
        )

    def register(self, c: ConsoleContext, path: Path, name: str) -> bool:
        """Say how to route it: where a route belongs is the app's choice."""
        slug = path.stem.removeprefix("api_").replace("_", "-")
        if self._page(c, path.stem) is None:  # named apart from the pages of the same resource
            routes = "api"
            one = "{" + singular(path.stem.removeprefix("api_")) + "}"
            lines = [
                f'router.{verb}("/{slug}{f"/{one}" if item else ""}", {path.stem}.{action})'
                f'.name("api.{slug}.{action}")'
                for action in self._actions(c)
                for verb, item in (_JSON_ACTIONS[action],)
            ]
        else:
            routes = "web"
            lines = [f'router.resource("{slug}", {path.stem}, only=["index"])']
        test_name = _component(path.stem) if "_" in name else name
        where = (
            "inside the auth group in app/routes/web.py"
            if c.params.get("auth") and routes == "web"
            else f"in app/routes/{routes}.py"
        )
        c.info(f"Route it, e.g. {where}: {'; '.join(lines)}")
        c.info(f"Then test it: make:test {test_name}")
        return True
