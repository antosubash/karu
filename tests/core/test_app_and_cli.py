"""Tests for Phase 1 App spine, packages, lifecycle helpers, TestClient, and console CLI."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from click.testing import CliRunner

import karu
from karu import (
    App,
    Options,
    Package,
    Registrar,
    Routes,
    ScopeError,
    StartupError,
    background,
    builder,
    on_finish,
    on_finish_for,
    once,
    once_for,
    services_of,
)
from karu._internal.errors import ForbiddenError, UnauthorizedError
from karu._internal.scope import bind_tx, reset_tx
from karu.cli import main as cli_main
from karu.config import Env, read_testing_env
from karu.console import Console, ConsoleContext, ServeCommand
from karu.cookie import new as new_cookie
from karu.crypt import generate_key
from karu.middleware import HandleCORS
from karu.routing import Router
from karu.testing import CommandTester, TestClient
from karu.web import Request, Response, created, html, json_response, no_content, redirect, text


class _Checks:
    def __init__(self) -> None:
        self.items: list[str] = []


class _FakeTx:
    def __init__(self) -> None:
        self.callbacks: list[Any] = []

    def after_commit(self, fn: Any) -> None:
        self.callbacks.append(fn)

    def commit(self) -> None:
        callbacks, self.callbacks = self.callbacks, []
        for fn in callbacks:
            fn()


class _DupCommand:
    name = "custom:dup"
    description = "Duplicate test command."

    async def handle(self, c: ConsoleContext) -> int:
        c.echo("dup")
        return 0


class _ProdConfirmCommand:
    name = "ops:wipe"
    description = "Test production confirmation."

    async def handle(self, c: ConsoleContext) -> int:
        if not c.confirm_to_proceed("Proceed with wipe?"):
            return 2
        c.info("wiped")
        return 0


class _SearchCommand:
    name = "ops:pick"
    description = "Test dynamic search prompt."

    async def handle(self, c: ConsoleContext) -> int:
        picked = c.search("Pick env", lambda q: [x for x in ("dev", "staging", "prod") if q in x])
        c.echo(f"selected={picked}")
        return 0


class _ChildPkg:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def register(self, r: Registrar) -> None:
        self.log.append("child")
        builder(r, _Checks).items.append("child")


class _GrandChildPkg:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def register(self, r: Registrar) -> None:
        self.log.append("grandchild")
        builder(r, _Checks).items.append("grandchild")


class _BranchPkg:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def register(self, r: Registrar) -> None:
        self.log.append("branch")
        r.packages(_GrandChildPkg(self.log), _ChildPkg(self.log))


class _ParentPkg:
    def __init__(self, log: list[str]) -> None:
        self.log = log

    def register(self, r: Registrar) -> None:
        self.log.append("parent")
        builder(r, _Checks).items.append("parent")
        r.packages(_BranchPkg(self.log), _ChildPkg(self.log))


def test_startup_error_aggregates_all_boot_errors() -> None:
    bad_env = read_testing_env({"SERVER_PORT": "not-a-number", "APP_DEBUG": "maybe"})

    def bad_routes(router: Router) -> None:
        async def h(request: Request) -> Response:
            del request
            return text("ok")

        router.get("/items/{a}", h).name("items")
        router.get("/items/{b}", h).name("items")
        router.get("/up", h)

    opts = Options(
        env=bad_env,
        cors=HandleCORS(allowed_origins=("*",), allow_credentials=True),
        routes=Routes(web=bad_routes, health="/up"),
        commands=(_DupCommand(), _DupCommand()),
        services=(_Checks(), _Checks()),
    )

    with pytest.raises(StartupError) as exc_info:
        App(opts)

    err = exc_info.value
    joined = str(err)
    assert len(err.errors) >= 7
    assert "SERVER_PORT" in joined
    assert "APP_DEBUG" in joined
    assert "allow_credentials=True" in joined
    assert "Conflicting routes" in joined
    assert "collides with health check" in joined
    assert "Duplicate CLI command name" in joined
    assert "Duplicate service type" in joined


async def test_packages_dedup_order_builders_and_override() -> None:
    log: list[str] = []

    def web(router: Router) -> None:
        async def check(request: Request) -> Response:
            del request
            return json_response({"items": services_of(_Checks).items})

        router.get("/checks", check)

    opts = Options(
        env=read_testing_env(),
        packages=(_ParentPkg(log), _ParentPkg(log)),
        routes=Routes(web=web),
    )

    async with TestClient(opts) as client:
        assert log == ["parent", "branch", "grandchild", "child"]
        assert client.app.services_of(_Checks).items == ["parent", "grandchild", "child"]
        resp = await client.get("/checks")
        resp.assert_ok().assert_json({"items": ["parent", "grandchild", "child"]})

    override = _Checks()
    override.items.append("override")
    override_app = App(
        Options(
            env=read_testing_env(),
            packages=(_ParentPkg([]),),
            services=(override,),
        )
    )
    assert override_app.services_of(_Checks) is override


async def test_once_finish_and_background_lifecycle() -> None:
    calls = {"once": 0, "once_for": 0}
    events: list[str] = []
    bg_finished = asyncio.Event()

    @once
    async def compute_token() -> str:
        calls["once"] += 1
        await asyncio.sleep(0.005)
        return "tok-1"

    @once_for
    async def fetch_user(user_id: int) -> str:
        calls["once_for"] += 1
        return f"user-{user_id}"

    def web(router: Router) -> None:
        async def handler(request: Request) -> Response:
            del request
            t1, t2 = await asyncio.gather(compute_token(), compute_token())
            u1 = await fetch_user(1)
            u1b = await fetch_user(1)
            u2 = await fetch_user(2)
            on_finish(lambda: events.append("finish-a"))
            on_finish_for("k", lambda: events.append("finish-old"))
            on_finish_for("k", lambda: events.append("finish-new"))

            async def bg_job() -> None:
                await asyncio.sleep(0.01)
                events.append("bg-done")
                bg_finished.set()

            background(bg_job)
            return json_response({"tokens": [t1, t2], "users": [u1, u1b, u2]})

        router.get("/work", handler)

    with pytest.raises(ScopeError):
        on_finish(lambda: None)

    app = App(Options(env=read_testing_env(), routes=Routes(web=web)))
    async with app.scope(with_finish=False):
        with pytest.raises(RuntimeError, match="finish support"):
            on_finish(lambda: None)

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=web))) as client:
        resp = await client.get("/work")
        resp.assert_ok().assert_json(
            {"tokens": ["tok-1", "tok-1"], "users": ["user-1", "user-1", "user-2"]}
        )
        assert calls == {"once": 1, "once_for": 2}
        assert events[:2] == ["finish-a", "finish-new"]
        assert await client.wait_background(timeout=1.0)
        assert bg_finished.is_set()
        assert "bg-done" in events

    # Verify background() defers until transaction commit when _tx_scope is bound.
    tx = _FakeTx()
    ran: list[str] = []
    async with app:
        async with app.scope():
            tok = bind_tx(tx)
            try:
                background(lambda: ran.append("committed"))
                assert ran == []
            finally:
                reset_tx(tok)
            tx.commit()
        assert await app.wait_background(timeout=1.0)
    assert ran == ["committed"]


async def test_test_client_fluent_assertions_and_clock_cookie_expiry() -> None:
    def web(router: Router) -> None:
        async def page(request: Request) -> Response:
            del request
            return html("<h1>Hello <span>Karu</span></h1><p>First</p><p>Second</p>")

        async def mk_created(request: Request) -> Response:
            del request
            return created({"id": 7, "tags": ["a", "b"]}, location="/items/7")

        async def empty(request: Request) -> Response:
            del request
            return no_content()

        async def redir(request: Request) -> Response:
            del request
            return redirect("/dest", status=302)

        async def forbid(request: Request) -> Response:
            del request
            raise ForbiddenError("no")

        async def unauth(request: Request) -> Response:
            del request
            raise UnauthorizedError("login")

        async def set_cookie(request: Request) -> Response:
            del request
            return text("set").with_cookie(new_cookie("ephem", "v1", max_age=60, secure=False))

        async def read_cookie(request: Request) -> Response:
            return json_response({"ephem": request.cookies.get("ephem")})

        router.get("/page", page).name("page")
        router.post("/items", mk_created)
        router.delete("/items/7", empty)
        router.get("/old", redir)
        router.get("/forbid", forbid)
        router.get("/unauth", unauth)
        router.get("/cookie/set", set_cookie)
        router.get("/cookie/read", read_cookie)

    async with TestClient(Options(env=read_testing_env(), routes=Routes(web=web))) as client:
        client.freeze_time(datetime(2026, 6, 1, 12, 0, tzinfo=UTC))
        assert client.get_route("page") == "http://localhost/page"

        (await client.get("/page")).assert_ok().assert_see("<span>Karu</span>").assert_dont_see(
            "Missing"
        ).assert_see_text("Hello Karu").assert_dont_see_text("<span>").assert_see_text_in_order(
            ["Hello", "Karu", "First", "Second"]
        )
        (await client.post("/items")).assert_created().assert_header(
            "Location", "/items/7"
        ).assert_json_path("id", 7).assert_json_path("tags.1", "b").assert_json_count(2, "tags")
        (await client.delete("/items/7")).assert_no_content()
        (await client.get("/missing")).assert_not_found()
        (await client.get("/forbid")).assert_forbidden()
        (await client.get("/unauth")).assert_unauthorized()
        (await client.get("/old")).assert_redirect("/dest", status=302)

        (await client.get("/cookie/set")).assert_cookie("ephem", "v1")
        client.travel(timedelta(seconds=30))
        (await client.get("/cookie/read")).assert_ok().assert_json({"ephem": "v1"})
        client.travel(timedelta(seconds=31))
        (await client.get("/cookie/read")).assert_ok().assert_json({"ephem": None})


async def test_console_commands_and_click_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def web(router: Router) -> None:
        async def home(request: Request) -> Response:
            del request
            return text("home")

        router.get("/", home).name("home")

    env_path = tmp_path / ".env"
    env_path.write_text("APP_NAME=Demo\nAPP_KEY=old\n", encoding="utf-8")

    # Non-production: confirm_to_proceed auto-proceeds
    dev_opts = Options(
        env=Env(
            {"APP_ENV": "local", "LOG_CHANNEL": "discard"},
            root=tmp_path,
        ),
        configure=lambda cfg, _: replace(cfg, app=replace(cfg.app, name="Demo")),
        routes=Routes(web=web),
        commands=(_ProdConfirmCommand(), _SearchCommand()),
    )
    async with TestClient(dev_opts) as client:
        assert (await client.command().run("help")).exit_code == 0
        list_res = await client.command().run("list")
        assert list_res.exit_code == 0
        assert "route:list" in list_res.output
        route_res = await client.command().run("route:list")
        assert route_res.exit_code == 0
        assert "home" in route_res.output
        assert "/up" in route_res.output
        info_res = await client.command().run("info")
        assert info_res.exit_code == 0
        assert "Demo" in info_res.output
        show_res = await client.command().run("key:generate", "--show")
        assert show_res.exit_code == 0
        assert show_res.output.strip().startswith("base64:")
        write_res = await client.command().run("key:generate", "--env-file", str(env_path))
        assert write_res.exit_code == 0
        updated_env = env_path.read_text(encoding="utf-8")
        assert "APP_KEY=base64:" in updated_env
        assert "APP_KEY=old" not in updated_env

        confirm_res = await client.command().run("ops:wipe")
        assert confirm_res.exit_code == 0
        assert "wiped" in confirm_res.output

        search_res = await client.command().answer_search("staging").run("ops:pick")
        assert search_res.exit_code == 0
        assert "selected=staging" in search_res.output

    # Production: confirm_to_proceed prompts unless --force
    prod_opts = Options(
        env=Env(
            {
                "APP_NAME": "Prod",
                "APP_ENV": "production",
                "APP_KEY": generate_key(),
                "LOG_CHANNEL": "discard",
            }
        ),
        commands=(_ProdConfirmCommand(),),
    )
    prod_app = App(prod_opts)
    denied = await CommandTester(prod_app).answer("n").run("ops:wipe")
    assert denied.exit_code == 2
    accepted = await CommandTester(prod_app).answer("y").run("ops:wipe")
    assert accepted.exit_code == 0
    forced = await CommandTester(prod_app).run("ops:wipe", "--force")
    assert forced.exit_code == 0

    # Ensure ServeCommand always passes proxy_headers=False to uvicorn.Config
    captured: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, cfg: uvicorn.Config, *, on_exit: Any = None, **_: Any) -> None:
            captured["proxy_headers"] = cfg.proxy_headers
            captured["host"] = cfg.host
            captured["port"] = cfg.port

        async def serve(self) -> None:
            captured["served"] = True

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _FakeServer)
    runner = Console(app=prod_app, commands=(ServeCommand(),))
    assert await runner.arun(("serve", "--host", "127.0.0.1", "--port", "9123")) == 0
    assert captured == {"proxy_headers": False, "host": "127.0.0.1", "port": 9123, "served": True}


def test_click_cli_commands(tmp_path: Path) -> None:
    cli = CliRunner()
    assert cli.invoke(cli_main, ["--version"]).exit_code == 0
    assert karu.__version__ in cli.invoke(cli_main, ["info"]).output
    assert "key:generate" in cli.invoke(cli_main, ["list"]).output
    assert "Available Commands" in cli.invoke(cli_main, ["help"]).output
    key_out = cli.invoke(cli_main, ["key:generate", "--show"])
    assert key_out.exit_code == 0
    assert key_out.output.strip().startswith("base64:")
    new_env = tmp_path / "fresh.env"
    gen_out = cli.invoke(cli_main, ["key:generate", "--env-file", str(new_env)])
    assert gen_out.exit_code == 0
    assert new_env.read_text(encoding="utf-8").startswith("APP_KEY=base64:")
    assert generate_key().startswith("base64:")


@dataclass(frozen=True)
class _SettingsPkg:
    setting: str
    log: list[str] = field(default_factory=list, compare=False)

    def register(self, r: Registrar) -> None:
        self.log.append(self.setting)


@dataclass(frozen=True)
class _BundlingPkg:
    log: list[str]
    fallback: bool = True

    def register(self, r: Registrar) -> None:
        r.packages(_SettingsPkg("bundled", self.log), fallback=self.fallback)


@dataclass(frozen=True)
class _WrappingPkg:
    log: list[str]

    def register(self, r: Registrar) -> None:
        r.packages(_SettingsPkg("own", self.log))


@pytest.mark.parametrize(
    ("packages", "ran"),
    [
        (lambda log: (_BundlingPkg(log),), "bundled"),
        (lambda log: (_SettingsPkg("own", log), _BundlingPkg(log)), "own"),
        (lambda log: (_WrappingPkg(log), _BundlingPkg(log)), "own"),
        (lambda log: (_SettingsPkg("own", log), _SettingsPkg("own", log)), "own"),
        (lambda log: (_SettingsPkg("own", log), _SettingsPkg("other", log)), "own"),
    ],
)
def test_a_package_that_loses_no_settings_is_skipped(
    packages: Callable[[list[str]], tuple[Package, ...]], ran: str
) -> None:
    log: list[str] = []
    App(Options(env=read_testing_env({}), packages=packages(log)))
    assert log == [ran]


@pytest.mark.parametrize(
    ("packages", "message"),
    [
        (lambda log: (_BundlingPkg(log), _SettingsPkg("own", log)), "before _BundlingPkg"),
        (
            lambda log: (_BundlingPkg(log), _WrappingPkg(log)),
            "List _WrappingPkg before _BundlingPkg",
        ),
        (
            lambda log: (_BundlingPkg(log, fallback=False), _SettingsPkg("own", log)),
            "before _BundlingPkg",
        ),
    ],
)
def test_a_package_whose_settings_would_be_ignored_stops_startup(
    packages: Callable[[list[str]], tuple[Package, ...]], message: str
) -> None:
    with pytest.raises(StartupError, match=message):
        App(Options(env=read_testing_env({}), packages=packages([])))


def test_a_package_that_register_adds_too_late_stops_startup() -> None:
    log: list[str] = []
    options = Options(
        env=read_testing_env({}),
        packages=(_BundlingPkg(log),),
        register=lambda r: r.packages(_SettingsPkg("own", log)),
    )
    with pytest.raises(StartupError, match="before _BundlingPkg"):
        App(options)


@dataclass(frozen=True)
class _BringsBothPkg:
    log: list[str]

    def register(self, r: Registrar) -> None:
        r.packages(_BundlingPkg(self.log), _SettingsPkg("own", self.log))


def test_the_message_says_how_to_order_what_one_package_brings() -> None:
    options = Options(env=read_testing_env({}), packages=(_BringsBothPkg([]),))
    with pytest.raises(StartupError, match=r"put _SettingsPkg first in its r\.packages"):
        App(options)
