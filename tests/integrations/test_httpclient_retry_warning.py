"""``retry()`` says when it does not apply, and the guide's webhook signing works."""

from __future__ import annotations

import base64
import secrets
import warnings
from pathlib import Path
from typing import Any

import httpx2
import pytest

from karu import App, httpclient
from karu.httpclient import HttpRetryWarning
from karu.testing import HttpFake


def _failing(calls: list[str]) -> httpx2.MockTransport:
    def _handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.method)
        return httpx2.Response(500)

    return httpx2.MockTransport(_handler)


@pytest.mark.parametrize("method", ["POST", "PATCH"])
async def test_retry_warns_at_the_line_that_sends(method: str) -> None:
    calls: list[str] = []
    client = httpclient.retry(3, backoff=0).with_transport(_failing(calls))

    with pytest.warns(HttpRetryWarning, match="allow_non_idempotent") as caught:
        await getattr(client, method.lower())("https://api.test/x")

    assert calls == [method]
    assert caught[0].filename == __file__


async def test_retry_warns_for_a_stream() -> None:
    client = httpclient.retry(1, backoff=0).with_transport(_failing([]))

    with pytest.warns(HttpRetryWarning) as caught:
        async with client.stream("POST", "https://api.test/x"):
            pass

    assert caught[0].filename == __file__


@pytest.mark.parametrize(("allow", "expected"), [(False, 1), (True, 3)])
async def test_saying_what_you_want_is_silent(allow: bool, expected: int) -> None:
    calls: list[str] = []
    client = httpclient.retry(2, backoff=0, allow_non_idempotent=allow)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await client.with_transport(_failing(calls)).post("https://api.test/x")

    assert len(calls) == expected


async def test_get_and_no_retries_are_silent() -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        await httpclient.retry(1, backoff=0).with_transport(_failing([])).get("https://a.test")
        await httpclient.retry(0).with_transport(_failing([])).post("https://a.test")


@pytest.mark.docs
async def test_the_guides_webhook_example_signs_what_it_sends() -> None:
    from standardwebhooks import Webhook

    import karu

    guide = (Path(karu.__file__).parent / "docs" / "integrations-and-io.md").read_text()
    section = guide.split("### Signed webhooks")[1]
    namespace: dict[str, Any] = {}
    exec(section.split("```python\n")[1].split("```")[0], namespace)  # noqa: S102
    secret = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    app = App()

    with HttpFake().fake("*", HttpFake.response("ok")) as fake:
        async with app.scope():
            await namespace["deliver"]("https://hooks.test/in", secret, {"id": 1})

    request = fake.recorded()[0][0]
    assert Webhook(secret).verify(request.content, dict(request.headers)) == {"id": 1}
