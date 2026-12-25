"""Regression tests for the review of the console, processes and the HTTP client."""

from __future__ import annotations

import io
import sys
import time
from pathlib import Path
from typing import Any

import httpx2
import pytest
from rich.console import Console as RichConsole

from karu import App, Options, httpclient, process
from karu.config.env import read_testing_env
from karu.console.builtin import KeyGenerateCommand
from karu.console.command import ConsoleContext
from karu.console.runner import Console
from karu.process.errors import ProcessTimeoutError
from karu.seed.commands import DbSeedCommand
from karu.testing import HttpFake


def _context(**kwargs: Any) -> tuple[ConsoleContext, io.StringIO]:
    out = io.StringIO()
    console = RichConsole(file=out, force_terminal=False, width=200)
    return ConsoleContext(console=console, **kwargs), out


@pytest.mark.parametrize("env_name", ["production", "prod", " PROD "])
def test_every_production_name_asks_for_confirmation(env_name: str) -> None:
    ctx, out = _context(env_name=env_name, input_fn=lambda _prompt: "n")
    assert ctx.confirm_to_proceed() is False
    assert "Command cancelled" in out.getvalue()


async def test_seeding_asks_in_prod() -> None:
    app = App(Options(env=read_testing_env({"APP_ENV": "prod", "APP_URL": "https://example.com"})))
    ctx, _ = _context(app=app, input_fn=lambda _prompt: "n")
    assert await DbSeedCommand().handle(ctx) == 1


def test_output_keeps_text_that_looks_like_an_emoji() -> None:
    ctx, out = _context()
    ctx.echo("cache:key:100:x")
    ctx.echo_raw("queue :bug: done")
    assert out.getvalue() == "cache:key:100:x\nqueue :bug: done\n"


@pytest.mark.parametrize(
    "url",
    ["postgresql://db/app?user=app&password=hunter2", "postgresql://u:hunter1@x hunter2@db/app"],
)
async def test_info_does_not_show_the_database_password(url: str) -> None:
    out = io.StringIO()
    cli = Console(
        app=App(Options(env=read_testing_env({"DB_URL": url}))),
        console=RichConsole(file=out, force_terminal=False, width=200),
    )
    assert await cli.arun(["info"]) == 0
    assert "db/app" in out.getvalue()
    assert "hunter" not in out.getvalue()
    assert "@x" not in out.getvalue()


async def test_isolated_needs_a_cache_that_processes_share() -> None:
    ran: list[str] = []

    class Sync:
        name = "sync"
        description = "Sync"

        async def handle(self, _c: ConsoleContext) -> int:
            ran.append("sync")
            return 0

    async def run(env: str, driver: str) -> tuple[int, str]:
        out = io.StringIO()
        app = App(Options(env=read_testing_env({"APP_ENV": env, "CACHE_DRIVER": driver})))
        console = RichConsole(file=out, force_terminal=False, width=200)
        cli = Console(app=app, commands=(Sync(),), console=console)
        return await cli.arun(["sync", "--isolated"], enter_app=False), out.getvalue()

    for driver in ("memory", "discard"):
        code, output = await run("local", driver)
        assert code == 1
        assert "CACHE_DRIVER" in output
    assert ran == []
    assert (await run("testing", "memory"))[0] == 0


async def test_key_generate_asks_for_a_production_file_in_another_environment(
    tmp_path: Path,
) -> None:
    env_file = tmp_path / ".env.production"
    env_file.write_text("APP_ENV=production\nAPP_KEY=base64:old\n")
    ctx, _ = _context(
        app=App(Options(env=read_testing_env())),
        env_name="testing",
        params={"show": False, "env_file": env_file},
        input_fn=lambda _prompt: "n",
    )
    assert await KeyGenerateCommand().handle(ctx) == 1
    assert "base64:old" in env_file.read_text()


async def test_key_generate_asks_before_replacing_a_production_key(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("APP_KEY=base64:old\n")
    params = {"show": False, "env_file": env_file}

    ctx, _ = _context(params=params, input_fn=lambda _prompt: "n")
    assert await KeyGenerateCommand().handle(ctx) == 1
    assert env_file.read_text() == "APP_KEY=base64:old\n"

    ctx, _ = _context(params=params, force=True)
    assert await KeyGenerateCommand().handle(ctx) == 0
    assert "base64:old\n" not in env_file.read_text()

    env_file.write_text("APP_ENV=local\nAPP_KEY=base64:old\n")
    ctx, _ = _context(params=params, input_fn=lambda _prompt: pytest.fail("asked"))
    assert await KeyGenerateCommand().handle(ctx) == 0

    env_file.write_text("APP_KEY=\n")  # nothing to lose
    ctx, _ = _context(params=params, input_fn=lambda _prompt: pytest.fail("asked"))
    assert await KeyGenerateCommand().handle(ctx) == 0


# --- processes -------------------------------------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell")
@pytest.mark.parametrize("limit", ["timeout", "idle_timeout"])
async def test_limits_apply_while_a_background_child_holds_the_output(limit: str) -> None:
    started = time.monotonic()
    with pytest.raises(ProcessTimeoutError) as exc_info:
        await getattr(process, limit)(0.2).shell("echo hi; sleep 20 &")
    assert time.monotonic() - started < 5
    assert exc_info.value.result.stdout == "hi\n"


async def test_a_failing_output_callback_stops_the_process() -> None:
    def fail(_text: str) -> None:
        raise LookupError("bad line")

    script = "import time; print('hi', flush=True); time.sleep(20)"
    started = time.monotonic()
    with pytest.raises(LookupError, match="bad line"):
        await process.PendingProcess().on_stdout(fail).run([sys.executable, "-c", script])
    assert time.monotonic() - started < 5


# --- HTTP client -----------------------------------------------------------------------------


async def test_headers_that_differ_in_case_are_sent_once() -> None:
    seen: list[list[str]] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        seen.append(request.headers.get_list("authorization"))
        return httpx2.Response(200, json={})

    client = httpclient.with_transport(httpx2.MockTransport(reply)).with_token("old")
    async with client:
        await client.get("https://api.test/", headers={"authorization": "Bearer new"})
        async with client.with_header("AUTHORIZATION", "Bearer newer") as newer:
            await newer.get("https://api.test/")
    assert seen == [["Bearer new"], ["Bearer newer"]]


async def test_header_values_reach_the_transport_unchanged() -> None:
    with HttpFake() as fake:
        await httpclient.get("https://api.test/", headers={"X-A": b"abc"})
        with pytest.raises(TypeError):
            await httpclient.get("https://api.test/", headers={"X-A": None})
    assert fake._recorded[0][0].headers["x-a"] == "abc"


async def test_facade_json_calls_take_a_payload_like_the_client() -> None:
    with HttpFake().fake("https://api.test/*", HttpFake.response({"ok": True})) as fake:
        for call in (httpclient.post_json, httpclient.put_json, httpclient.patch_json):
            assert await call("https://api.test/items", {"name": "a"}) == {"ok": True}
    assert [request.content for request, _ in fake._recorded] == [b'{"name":"a"}'] * 3


class _Stdin(io.StringIO):
    def __init__(self, text: str, *, tty: bool) -> None:
        super().__init__(text)
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


def test_a_secret_is_not_shown_while_it_is_typed(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def _getpass(prompt: str) -> str:
        asked.append(prompt)
        return " typed with spaces "

    monkeypatch.setattr("getpass.getpass", _getpass)
    monkeypatch.setattr(sys, "stdin", _Stdin("shown\n", tty=True))
    ctx, out = _context()
    assert ctx.secret("Password") == " typed with spaces "
    assert asked == ["Password: "]
    assert out.getvalue() == ""


@pytest.mark.parametrize(
    ("piped", "answer"),
    [("from a pipe\n", "from a pipe"), (" from Windows \r\n", " from Windows "), ("", "")],
)
def test_a_secret_can_be_piped_in(monkeypatch: pytest.MonkeyPatch, piped: str, answer: str) -> None:
    monkeypatch.setattr("getpass.getpass", lambda _prompt: pytest.fail("asked the terminal"))
    monkeypatch.setattr(sys, "stdin", _Stdin(piped, tty=False))
    assert _context()[0].secret("Password") == answer


def test_a_secret_uses_the_injected_answers() -> None:
    assert _context(input_fn=lambda _prompt: "hunter2")[0].secret("Password") == "hunter2"


def test_questions_without_an_input_stream_have_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stdin", None)
    ctx, _ = _context()
    assert ctx.secret("Password") == ""
    assert ctx.ask("Name", "Ada") == "Ada"
    assert _context(input_fn=lambda _prompt: "hunter2")[0].secret("Password") == "hunter2"
