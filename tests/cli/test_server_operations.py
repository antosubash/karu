"""How ``serve`` stops and fails: exit codes, cut-off requests and JSON lines."""

from __future__ import annotations

import asyncio
import json
import socket

import httpx2
import pytest

from karu import App, Options, Routes
from karu.config.env import read_testing_env
from karu.console._serve import GracefulServer, build_uvicorn_config
from karu.console.runner import Console
from karu.routing import Router
from karu.testing.asgi import call_asgi
from karu.web import Request, Response, text

# What Uvicorn says when it gives up on a running request.
_UVICORN_REASON = "Task cancelled, timeout graceful shutdown exceeded"


async def test_a_busy_port_exits_like_any_failed_command() -> None:
    app = App(Options(env=read_testing_env()))
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        console = Console(app=app, commands=app.commands)
        assert await console.arun(["serve", f"--port={port}"]) == 1


def _slow_app(started: asyncio.Event) -> App:
    async def slow(request: Request) -> Response:
        del request
        started.set()
        await asyncio.sleep(60)
        return text("late")

    def web(router: Router) -> None:
        router.get("/slow", slow)

    return App(Options(env=read_testing_env(), routes=Routes(web=web)))


@pytest.mark.parametrize("reason", [_UVICORN_REASON, "anything else"])
async def test_a_request_cut_off_by_shutdown_answers_503(reason: str) -> None:
    started = asyncio.Event()
    async with _slow_app(started) as app:
        request = asyncio.create_task(call_asgi(app, path="/slow"))
        await started.wait()
        request.cancel(reason)
        if reason == _UVICORN_REASON:
            response = await request
            assert response.status == 503
            assert "shutting down" in response.text
        else:  # any other cancellation is not Karu's to swallow
            with pytest.raises(asyncio.CancelledError):
                await request


async def test_the_listening_line_is_json_when_the_logs_are(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Server:
        def __init__(self, config: object, *, on_listening: object, **_: object) -> None:
            self._listening = on_listening

        async def serve(self) -> None:
            assert callable(self._listening)
            self._listening(8000)

    monkeypatch.setattr("karu.console.builtin.GracefulServer", _Server)
    env = read_testing_env({"LOG_FORMAT": "json", "LOG_CHANNEL": "stderr", "LOG_LEVEL": "info"})
    app = App(Options(env=env))
    assert await Console(app=app, commands=app.commands).arun(["serve"]) == 0

    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line]
    said = [line["detail"] for line in lines if line["event"] == "server.listening"]
    assert said == ["Listening on http://localhost:8000"]


async def test_a_cut_off_request_cleans_up_and_answers_503_on_a_real_server() -> None:
    cleaned: list[str] = []
    started = asyncio.Event()

    async def slow(request: Request) -> Response:
        del request
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.3)  # such as a rollback
            cleaned.append("request cleaned up")
        return text("late")

    def web(router: Router) -> None:
        router.get("/slow", slow)

    async def closing() -> None:
        cleaned.append("app shut down")

    app = App(
        Options(
            env=read_testing_env(),
            routes=Routes(web=web),
            register=lambda r: r.on_shutdown(closing),
        )
    )
    server = GracefulServer(build_uvicorn_config(app, host="127.0.0.1", port=0, shutdown_timeout=1))
    ports: list[int] = []
    server.on_listening = ports.append
    serving = asyncio.create_task(server.serve())
    while not ports:
        await asyncio.sleep(0.01)
    async with httpx2.AsyncClient() as client:
        request = asyncio.create_task(client.get(f"http://127.0.0.1:{ports[0]}/slow"))
        await started.wait()
        server.should_exit = True
        response = await request
    await serving

    assert response.status_code == 503
    assert cleaned == ["request cleaned up", "app shut down"]
