"""Tests for Phase 6 Slice 6-1: karu.httpclient, karu.process, HttpFake, and ProcessFake."""

from __future__ import annotations

import asyncio
import base64
import os
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import parse_qs

import httpx2
import pytest

from karu import httpclient, process
from karu.httpclient import Client, HttpClientError, HttpConnectionError
from karu.process import PendingProcess, ProcessError, ProcessTimeoutError, Result
from karu.testing import HttpFake, ProcessFake
from karu.testing.httpclient import current_http_fake
from karu.testing.process import current_process_fake


class _ChunkStream(httpx2.AsyncByteStream):
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


# ---------------------------------------------------------------------------
# karu.httpclient + HttpFake
# ---------------------------------------------------------------------------


def test_client_is_immutable_and_has_safe_defaults() -> None:
    base = Client()
    assert base._follow_redirects is False
    assert base._timeout == 30.0
    assert base._connect_timeout == 10.0

    derived = (
        base.base_url("https://api.example.com/v1")
        .with_header("X-One", "1")
        .with_headers({"X-Two": "2"})
        .with_token("secret-token")
        .with_url_parameters(user="jane doe")
        .accept_json()
        .timeout(5.0)
        .connect_timeout(2.0)
        .with_follow_redirects(True)
    )
    assert base._base_url == ""
    assert base._headers == ()
    assert base._url_params == ()
    assert base._follow_redirects is False
    assert base._timeout == 30.0
    assert base._connect_timeout == 10.0

    assert derived._follow_redirects is True
    assert derived._timeout == 5.0
    assert derived._connect_timeout == 2.0


async def test_client_url_template_encoding_and_single_pass_substitution() -> None:
    with HttpFake() as fake:
        fake.fake("https://api.example.com/v1/*", fake.response(json={"ok": True}))
        client = (
            httpclient.base_url("https://api.example.com/v1")
            .with_url_parameters(org="acme/corp inc", name="{org}")
            .accept_json()
        )
        resp = await client.get("/orgs/{org}/members/{name}")
        assert resp.ok
        assert resp.successful
        assert not resp.failed
        assert not resp.client_error
        assert not resp.server_error
        assert resp.json() == {"ok": True}

        sent_req, _ = fake.recorded()[0]
        assert str(sent_req.url) == (
            "https://api.example.com/v1/orgs/acme%2Fcorp%20inc/members/%7Borg%7D"
        )
        assert sent_req.headers["accept"] == "application/json"


@pytest.mark.parametrize(
    ("template", "params"),
    [
        ("/orgs/7/users/{id}", {"id": ".."}),
        ("/users/{id}/avatar", {"id": "."}),
        ("/users/{id}", {"id": ""}),
        ("/files/{name}{ext}?page=1", {"name": ".", "ext": "."}),
    ],
)
async def test_url_parameters_cannot_change_the_path(template: str, params: dict[str, str]) -> None:
    with HttpFake() as fake:
        client = httpclient.base_url("https://api.example.com").with_url_parameters(**params)
        with pytest.raises(ValueError, match="path segment"):
            await client.delete(template)
        assert fake.recorded() == []


async def test_url_parameters_may_hold_dots_elsewhere() -> None:
    with HttpFake() as fake:
        fake.fake("https://api.example.com/*", fake.response(json={}))
        client = httpclient.base_url("https://api.example.com").with_url_parameters(id="..")
        await client.get("/v1..2/{id}.png?name={id}#{id}")
        assert str(fake.recorded()[0][0].url).startswith(
            "https://api.example.com/v1..2/...png?name=.."
        )


async def test_client_auth_headers_form_json_multipart_and_attach() -> None:
    with HttpFake() as fake:
        fake.fake("https://example.test/*", fake.response(json={"saved": True}, status=201))

        # Bearer token + custom headers
        r1 = (
            await httpclient.with_token("tok123")
            .with_header("X-Trace", "abc")
            .get("https://example.test/bearer")
        )
        assert r1.status == 201
        req1 = fake.recorded()[-1][0]
        assert req1.headers["authorization"] == "Bearer tok123"
        assert req1.headers["x-trace"] == "abc"

        # Basic auth
        await httpclient.with_basic_auth("alice", "s3cr3t").get("https://example.test/basic")
        req2 = fake.recorded()[-1][0]
        expected_b64 = base64.b64encode(b"alice:s3cr3t").decode("ascii")
        assert req2.headers["authorization"] == f"Basic {expected_b64}"

        # Form body
        await httpclient.as_form().post(
            "https://example.test/form",
            data={"name": "karu", "kind": "framework"},
        )
        req3 = fake.recorded()[-1][0]
        assert "application/x-www-form-urlencoded" in req3.headers["content-type"]
        assert parse_qs(req3.content.decode("utf-8")) == {"name": ["karu"], "kind": ["framework"]}

        # JSON body
        await httpclient.as_json().post("https://example.test/json", data={"hello": "world"})
        req4 = fake.recorded()[-1][0]
        assert "application/json" in req4.headers["content-type"]
        assert req4.content == b'{"hello":"world"}'

        # Multipart + attach
        await (
            httpclient.as_multipart()
            .attach("avatar", b"png-bytes", filename="a.png", content_type="image/png")
            .post("https://example.test/upload", data={"caption": "hi"})
        )
        req5 = fake.recorded()[-1][0]
        assert "multipart/form-data" in req5.headers["content-type"]
        assert b"png-bytes" in req5.content
        assert b'filename="a.png"' in req5.content
        assert b"image/png" in req5.content


async def test_client_json_helpers_and_ensure_successful() -> None:
    with HttpFake() as fake:
        fake.fake("https://api.test/ok", fake.response(json={"value": 42}))
        fake.fake(
            "https://api.test/client-err",
            fake.response("nope", status=404, headers={"X-Reason": "missing"}),
        )
        fake.fake("https://api.test/server-err", fake.response("boom", status=502))

        assert await httpclient.get_json("https://api.test/ok") == {"value": 42}
        assert await httpclient.post_json("https://api.test/ok", json={"a": 1}) == {"value": 42}
        assert await httpclient.put_json("https://api.test/ok", json={"a": 2}) == {"value": 42}
        assert await httpclient.patch_json("https://api.test/ok", json={"a": 3}) == {"value": 42}
        assert await httpclient.delete_json("https://api.test/ok") == {"value": 42}

        err_404 = await httpclient.get("https://api.test/client-err")
        assert err_404.failed
        assert err_404.client_error
        assert not err_404.server_error
        assert err_404.header("x-reason") == "missing"
        assert err_404.header("missing", "fallback") == "fallback"
        assert err_404.body == b"nope"
        assert err_404.text == "nope"
        with pytest.raises(HttpClientError) as exc_info:
            err_404.ensure_successful()
        assert exc_info.value.response is err_404

        err_502 = await httpclient.get("https://api.test/server-err")
        assert err_502.server_error
        with pytest.raises(HttpClientError):
            err_502.ensure_successful()


async def test_client_retry_on_503_with_backoff_and_transport_error() -> None:
    sleeps: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        await real_sleep(0)

    monkey = pytest.MonkeyPatch()
    monkey.setattr(asyncio, "sleep", fake_sleep)
    try:
        with HttpFake() as fake:
            fake.sequence(
                [
                    fake.response("unavailable-1", status=503),
                    fake.response("unavailable-2", status=503),
                    fake.response(json={"recovered": True}, status=200),
                ]
            )
            client = httpclient.retry(2, backoff=0.01)
            resp = await client.get("https://retry.test/resource")
            await client.close()

            assert resp.ok
            assert resp.json() == {"recovered": True}
            assert sleeps == [0.01, 0.02]
            fake.assert_sent_count(3)

        # Exhausted transport error raises HttpConnectionError
        attempts = 0

        def _failing_handler(request: httpx2.Request) -> httpx2.Response:
            nonlocal attempts
            attempts += 1
            raise httpx2.ConnectError("connection refused", request=request)

        failing = (
            Client().with_transport(httpx2.MockTransport(_failing_handler)).retry(1, backoff=0.01)
        )
        with pytest.raises(HttpConnectionError, match="connection refused"):
            await failing.get("https://down.test/")
        await failing.close()
        assert attempts == 2
    finally:
        monkey.undo()


async def test_client_follow_redirects_default_false_and_close() -> None:
    def _redirect_handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/start":
            return httpx2.Response(302, headers={"Location": "https://redir.test/end"})
        return httpx2.Response(200, text="arrived")

    transport = httpx2.MockTransport(_redirect_handler)
    default_client = Client().with_transport(transport)
    r_no_follow = await default_client.get("https://redir.test/start")
    assert r_no_follow.status == 302
    assert r_no_follow.header("location") == "https://redir.test/end"
    assert default_client._client is not None
    await default_client.close()
    assert default_client._client is None
    # Closing twice is safe
    await default_client.close()

    follow_client = Client().with_transport(transport).with_follow_redirects(True)
    r_follow = await follow_client.get("https://redir.test/start")
    assert r_follow.status == 200
    assert r_follow.text == "arrived"
    await follow_client.close()


async def test_fluent_clones_reuse_one_client_and_isolate_cookies_and_transports() -> None:
    seen: list[tuple[str, dict[str, str], object]] = []

    def _handler(request: httpx2.Request) -> httpx2.Response:
        seen.append((request.url.path, dict(request.headers), request.extensions.get("timeout")))
        if request.url.path == "/set-cookie":
            return httpx2.Response(200, headers={"Set-Cookie": "sid=secret; Path=/"})
        if request.url.path == "/redir":
            return httpx2.Response(302, headers={"Location": "https://api.test/done"})
        return httpx2.Response(200, text="ok")

    transport = httpx2.MockTransport(_handler)
    async with Client().with_transport(transport) as base:
        await base.timeout(5.0).connect_timeout(1.5).get("https://api.test/set-cookie")
        first_client = base._client
        assert first_client is not None

        for idx in range(5):
            clone = base.timeout(10.0 + idx).with_header("X-Call", str(idx))
            await clone.get("https://api.test/next")
            assert clone._client is first_client

        # Per-request follow_redirects works on the shared client
        no_redir = await base.get("https://api.test/redir")
        yes_redir = await base.with_follow_redirects(True).get("https://api.test/redir")
        assert (no_redir.status, yes_redir.status) == (302, 200)
        assert base._client is first_client

        # Closing a clone with a different transport leaves the original open
        other_transport = httpx2.MockTransport(lambda _req: httpx2.Response(200, text="other"))
        async with base.with_transport(other_transport) as other:
            assert (await other.get("https://other.test/")).text == "other"
            assert other._client is not first_client
        assert not first_client.is_closed

    assert first_client.is_closed
    # Set-Cookie from /set-cookie must not leak onto subsequent requests
    assert all("cookie" not in headers for path, headers, _ in seen if path == "/next")
    # Per-request timeouts reached httpx2
    assert seen[0][2] == {"connect": 1.5, "read": 5.0, "write": 5.0, "pool": 5.0}
    assert seen[1][2] == {"connect": 10.0, "read": 10.0, "write": 10.0, "pool": 10.0}


async def test_client_streaming_response() -> None:
    def _stream_handler(_request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, stream=_ChunkStream([b"hello ", b"stream", b"!"]))

    client = Client().with_transport(httpx2.MockTransport(_stream_handler))
    collected: list[bytes] = []
    async with client.stream("GET", "https://stream.test/data") as resp:
        assert resp.ok
        async for chunk in resp.aiter_bytes():
            collected.append(chunk)
    await client.close()
    assert collected == [b"hello ", b"stream", b"!"]


def test_httpclient_json_helpers_return_json_value_not_any() -> None:
    from karu.httpclient import JsonValue
    from karu.httpclient import facade as http_facade

    assert JsonValue is not None
    for name in ("get_json", "post_json", "put_json", "patch_json", "delete_json"):
        assert getattr(Client, name).__annotations__["return"] == "JsonValue"
        assert getattr(http_facade, name).__annotations__["return"] == "JsonValue"


async def test_http_fake_assertions_stray_prevention_and_contextvar_cleanup() -> None:
    assert current_http_fake() is None

    with HttpFake() as fake:
        assert current_http_fake() is fake
        fake.prevent_stray_requests()
        fake.fake("https://allowed.test/*", lambda req: fake.response(f"hi {req.method}"))
        fake.assert_nothing_sent()

        resp = await httpclient.get("https://allowed.test/hello")
        assert resp.text == "hi GET"

        with pytest.raises(AssertionError, match="Stray HTTP request prevented"):
            await httpclient.get("https://blocked.test/nope")

        fake.assert_sent("https://allowed.test/*")
        fake.assert_sent(lambda req, res: req.method == "GET" and res.ok)
        fake.assert_sent_count(1)
        fake.assert_not_sent("https://other.test/*")

        with pytest.raises(AssertionError):
            fake.assert_nothing_sent()
        with pytest.raises(AssertionError):
            fake.assert_not_sent("https://allowed.test/*")
        with pytest.raises(AssertionError):
            fake.assert_sent_count(99)

    assert current_http_fake() is None

    # Async responder + sequence exhaustion & repeat_last
    with HttpFake() as fake:

        async def async_responder(_req: httpx2.Request) -> httpx2.Response:
            await asyncio.sleep(0)
            return fake.response("async-ok")

        fake.fake("https://async.test/*", async_responder)
        fake.sequence([fake.response("one"), fake.response("two")], pattern="https://seq.*")
        fake.sequence(
            [fake.response("first"), fake.response("last")],
            pattern="https://rep.*",
            repeat_last=True,
        )

        assert (await httpclient.get("https://async.test/1")).text == "async-ok"
        assert (await httpclient.get("https://seq.test/")).text == "one"
        assert (await httpclient.get("https://seq.test/")).text == "two"
        with pytest.raises(AssertionError, match="exhausted"):
            await httpclient.get("https://seq.test/")

        assert (await httpclient.get("https://rep.test/")).text == "first"
        assert (await httpclient.get("https://rep.test/")).text == "last"
        assert (await httpclient.get("https://rep.test/")).text == "last"

    assert current_http_fake() is None


async def test_http_fake_isolated_per_task() -> None:
    async def run_with(label: str) -> str:
        with HttpFake() as fake:
            fake.fake("https://iso.test/*", fake.response(label))
            await asyncio.sleep(0.01)
            return (await httpclient.get("https://iso.test/x")).text

    a, b = await asyncio.gather(run_with("alpha"), run_with("beta"))
    assert (a, b) == ("alpha", "beta")


# ---------------------------------------------------------------------------
# karu.process + ProcessFake
# ---------------------------------------------------------------------------


async def test_process_real_stdout_stderr_stdin_env_cwd_and_exit_code() -> None:
    marker = "KARU_PHASE6_TEST_VAR"
    assert marker not in os.environ

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp).resolve()
        code = (
            "import os, sys; "
            f"val = os.environ.get({marker!r}, ''); "
            "data = sys.stdin.read(); "
            "print(f'{os.getcwd()}|{val}|{data}', end=''); "
            "print('warn-line', file=sys.stderr, end='')"
        )
        res = (
            await process.path(tmp_path)
            .env({marker: "hello-env"})
            .input("hello-stdin")
            .run([sys.executable, "-c", code])
        )
        assert marker not in os.environ
        assert res.successful
        assert not res.failed
        assert res.returncode == 0
        assert res.duration_ms >= 0.0
        parts = res.stdout.split("|")
        assert Path(parts[0]).resolve() == tmp_path
        assert parts[1:] == ["hello-env", "hello-stdin"]
        assert res.stderr == "warn-line"
        assert res.ensure_successful() is res

    # Non-zero exit raises ProcessError via ensure_successful()
    bad = await process.run(
        [sys.executable, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"]
    )
    assert bad.failed
    assert bad.returncode == 3
    with pytest.raises(ProcessError) as exc_info:
        bad.ensure_successful()
    assert exc_info.value.result is bad


async def test_process_streaming_callbacks() -> None:
    out_parts: list[str] = []
    err_parts: list[str] = []
    script = (
        "import sys; "
        "sys.stdout.write('chunk1 '); sys.stdout.flush(); "
        "sys.stdout.write('chunk2'); sys.stdout.flush(); "
        "sys.stderr.write('err1'); sys.stderr.flush()"
    )
    res = (
        await PendingProcess()
        .on_stdout(out_parts.append)
        .on_stderr(err_parts.append)
        .run([sys.executable, "-c", script])
    )
    assert res.successful
    assert "".join(out_parts) == "chunk1 chunk2"
    assert "".join(err_parts) == "err1"


async def test_process_timeout_and_idle_timeout_kill_hung_process() -> None:
    # Hard wall-clock timeout
    t0 = time.monotonic()
    with pytest.raises(ProcessTimeoutError) as exc_info:
        await process.timeout(0.2).run([sys.executable, "-c", "import time; time.sleep(10)"])
    elapsed = time.monotonic() - t0
    assert elapsed < 3.0
    assert exc_info.value.result.failed

    # Idle timeout triggers when silent
    t1 = time.monotonic()
    with pytest.raises(ProcessTimeoutError, match="idle timeout"):
        await process.idle_timeout(0.2).run([sys.executable, "-c", "import time; time.sleep(10)"])
    assert (time.monotonic() - t1) < 3.0

    # Idle timeout does NOT trigger when output keeps arriving
    chatty = (
        "import sys, time\nfor i in range(4):\n    print(i, flush=True)\n    time.sleep(0.08)\n"
    )
    res = await process.idle_timeout(0.35).run([sys.executable, "-c", chatty])
    assert res.successful
    assert res.stdout.splitlines() == ["0", "1", "2", "3"]


async def test_process_start_terminate_and_wait() -> None:
    proc = await process.start([sys.executable, "-c", "import time; time.sleep(10)"])
    assert proc.pid > 0
    assert proc.running()
    proc.terminate()
    rc = await asyncio.wait_for(proc.wait(), timeout=2.0)
    assert rc != 0
    assert not proc.running()


async def test_process_shell_and_quietly_immutability() -> None:
    base = PendingProcess()
    derived = base.quietly().env({"A": "1"}).timeout(5.0)
    assert base._quietly is False
    assert base._env == ()
    assert derived._quietly is True
    assert derived._timeout == 5.0

    res = await process.shell(f"{sys.executable} -c \"print('shell-ok', end='')\"")
    assert res.successful
    assert res.stdout == "shell-ok"


async def test_process_fake_wildcards_sequences_stray_and_cleanup() -> None:
    assert current_process_fake() is None

    with ProcessFake() as fake:
        assert current_process_fake() is fake
        fake.prevent_stray_processes()
        fake.assert_nothing_ran()

        fake.fake("git status*", fake.result(stdout="clean\n"))
        fake.fake("echo *", lambda cmd: fake.result(stdout=cmd.removeprefix("echo ")))
        fake.sequence(
            [fake.result(stdout="try1", exit_code=1), fake.result(stdout="try2", exit_code=0)],
            pattern="retry-cmd*",
        )
        fake.sequence(
            [fake.result(stdout="r1"), fake.result(stdout="rlast")],
            pattern="repeat-cmd*",
            repeat_last=True,
        )

        r_git = await process.run(["git", "status", "--short"])
        assert r_git.stdout == "clean\n"
        assert r_git.successful

        r_echo = await process.shell("echo hello")
        assert r_echo.stdout == "hello"

        assert (await process.shell("retry-cmd")).returncode == 1
        assert (await process.shell("retry-cmd")).returncode == 0
        with pytest.raises(AssertionError, match="exhausted"):
            await process.shell("retry-cmd")

        assert (await process.shell("repeat-cmd")).stdout == "r1"
        assert (await process.shell("repeat-cmd")).stdout == "rlast"
        assert (await process.shell("repeat-cmd")).stdout == "rlast"

        # start() is also intercepted without spawning an OS process
        started = await process.start(["git", "status"])
        assert started.pid == 0
        assert not started.running()
        assert await started.wait() == 0

        with pytest.raises(AssertionError, match="Stray process execution prevented"):
            await process.shell("rm -rf /should-never-run")

        fake.assert_ran("git status*")
        fake.assert_ran(lambda cmd, res: cmd == "echo hello" and res.stdout == "hello")
        fake.assert_ran_times("git status*", 2)
        fake.assert_not_ran("docker*")

        with pytest.raises(AssertionError):
            fake.assert_nothing_ran()
        with pytest.raises(AssertionError):
            fake.assert_not_ran("echo*")
        with pytest.raises(AssertionError):
            fake.assert_ran_times("git status*", 99)

        assert isinstance(fake.recorded()[0][1], Result)

    assert current_process_fake() is None
