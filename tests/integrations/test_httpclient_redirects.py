"""Round 5 DX regressions: HTTP client redirects and fake predicate arity."""

from __future__ import annotations

import gzip

import httpx2
import pytest

from karu import Options, httpclient, process
from karu.httpclient import Client, HttpClientError
from karu.testing import HttpFake, ProcessFake, TestClient


def _redirecting(http: HttpFake) -> None:
    http.fake(
        "https://r.example.test/old",
        HttpFake.response("", status=301, headers={"Location": "https://r.example.test/new"}),
    )
    http.fake("https://r.example.test/new", HttpFake.response("fresh"))


async def test_with_follow_redirects_without_argument_enables_redirects() -> None:
    async with TestClient(Options()) as c:
        with c.fake_http() as http:
            _redirecting(http)
            resp = await c.app.http.with_follow_redirects().get("https://r.example.test/old")
            assert resp.status == 200
            assert resp.text == "fresh"


async def test_redirects_are_off_by_default_and_can_be_disabled_explicitly() -> None:
    with HttpFake() as http:
        _redirecting(http)
        client = Client()
        assert (await client.get("https://r.example.test/old")).status == 301
        off = client.with_follow_redirects().with_follow_redirects(False)
        assert (await off.get("https://r.example.test/old")).status == 301


async def test_http_fake_accepts_single_argument_predicates() -> None:
    with HttpFake() as http:
        http.fake("*", HttpFake.response("ok"))
        await Client().with_header("If-None-Match", '"v1"').get("https://x.example.test/feed")
        http.assert_sent(lambda req: req.headers["If-None-Match"] == '"v1"')
        http.assert_sent(lambda req, resp: resp is not None and resp.status_code == 200)
        http.assert_not_sent(lambda req: req.method == "POST")


async def test_process_fake_accepts_single_argument_predicates() -> None:
    with ProcessFake() as fake:
        fake.fake("git *", fake.result(stdout="ok"))
        await process.run(["git", "status"])
        fake.assert_ran(lambda cmd: cmd.startswith("git"))
        fake.assert_ran_times(lambda cmd: "status" in cmd, 1)
        fake.assert_ran(lambda cmd, result: result.stdout == "ok")


def _redirect_with_body(request: httpx2.Request) -> httpx2.Response:
    if request.url.path == "/end":
        return httpx2.Response(200, text="end")
    body = gzip.compress(b"x" * int(request.url.path[1:]))
    headers = {"location": "/end", "content-encoding": "gzip"}
    return httpx2.Response(302, headers=headers, stream=httpx2.ByteStream(body))


async def test_followed_redirects_are_held_to_max_response_bytes() -> None:
    client = (
        httpclient.with_transport(httpx2.MockTransport(_redirect_with_body))
        .with_follow_redirects()
        .max_response_bytes(1_000)
    )
    async with client:
        assert (await client.get("https://example.com/1000")).text == "end"
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            await client.get("https://example.com/1001")
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            async with client.stream("GET", "https://example.com/1001"):
                pass


async def test_clones_of_one_client_keep_their_own_redirect_limit() -> None:
    client = httpclient.with_transport(httpx2.MockTransport(_redirect_with_body))
    client = client.with_follow_redirects()
    async with client:
        assert (await client.get("https://example.com/5000")).text == "end"
        with pytest.raises(HttpClientError, match="max_response_bytes"):
            await client.max_response_bytes(1_000).get("https://example.com/5000")
        assert (await client.max_response_bytes(9_000).get("https://example.com/5000")).ok
