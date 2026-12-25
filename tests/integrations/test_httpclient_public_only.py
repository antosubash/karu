"""``public_only()`` connects to public addresses only. Nothing here leaves the machine."""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import AsyncGenerator, Iterable
from typing import Any

import httpcore2
import httpx2
import pytest

from karu import App, httpclient
from karu.httpclient import BlockedAddressError, Client, HttpConnectionError
from karu.httpclient._public_only import PublicOnlyTransport, is_public
from karu.testing import HttpFake

LOOPBACK = ["127.0.0.0/8"]


@pytest.fixture
async def server() -> AsyncGenerator[tuple[int, list[str]]]:
    """A loopback server that records request heads; ``/to/<url>`` redirects to it."""
    seen: list[str] = []

    async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while head := (await reader.readuntil(b"\r\n\r\n")).decode():
                seen.append(head)
                target = head.split(" ")[1]
                if target.startswith("/to/"):
                    reply = f"302 Found\r\nlocation: {target[4:]}\r\ncontent-length: 0\r\n\r\n"
                else:
                    reply = "200 OK\r\ncontent-length: 2\r\n\r\nok"
                writer.write(f"HTTP/1.1 {reply}".encode())
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    listener = await asyncio.start_server(_serve, "127.0.0.1", 0)
    try:
        yield listener.sockets[0].getsockname()[1], seen
    finally:
        listener.close()


def _resolve_to(monkeypatch: pytest.MonkeyPatch, *answers: list[str]) -> list[str]:
    """Answer each lookup with the next list of addresses, and record the names asked."""
    asked: list[str] = []

    async def _getaddrinfo(host: str, port: int, **_: Any) -> list[Any]:
        asked.append(host)
        addresses = answers[min(len(asked), len(answers)) - 1]
        return [(0, 0, 0, "", (address, port)) for address in addresses]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _getaddrinfo)
    return asked


class _Dialler(httpcore2.AsyncNetworkBackend):
    """Record what would be dialled; every connection is refused."""

    def __init__(self) -> None:
        self.dialled: list[str] = []

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        self.dialled.append(host)
        raise httpcore2.ConnectError("refused")


@pytest.mark.parametrize(
    "address",
    [
        *("127.0.0.1", "0.0.0.0", "10.0.0.1", "172.16.0.1", "192.168.1.1", "100.64.0.1"),  # noqa: S104
        *("169.254.169.254", "168.63.129.16", "192.0.0.8", "192.88.99.1", "224.0.0.1"),
        *("255.255.255.255", "240.0.0.1", "198.18.0.1", "::", "::1", "fe80::1", "fc00::1"),
        *("fec0::1", "ff02::1", "::127.0.0.1", "::ffff:127.0.0.1", "::ffff:10.0.0.1"),
        *("64:ff9b::7f00:1", "64:ff9b::a00:1", "64:ff9b:1::1", "2001::1", "2001:db8::1"),
        *("2002:7f00:1::", "3fff::1", "100::1"),
    ],
)
def test_addresses_that_are_not_public(address: str) -> None:
    assert not is_public(ipaddress.ip_address(address))


@pytest.mark.parametrize(
    "address",
    ["1.1.1.1", "93.184.216.34", "2606:4700::1111", "::ffff:1.1.1.1", "64:ff9b::101:101"],
)
def test_public_addresses(address: str) -> None:
    assert is_public(ipaddress.ip_address(address))


def test_allow_matches_after_unwrapping() -> None:
    allow = (ipaddress.ip_network("127.0.0.0/8"),)
    assert is_public(ipaddress.ip_address("::ffff:127.0.0.1"), allow)
    assert not is_public(ipaddress.ip_address("10.0.0.1"), allow)


@pytest.mark.parametrize(
    "host", ["127.0.0.1", "localhost", "2130706433", "0x7f000001", "127.1", "0", "[::1]"]
)
async def test_loopback_is_refused_however_it_is_spelled(
    server: tuple[int, list[str]], host: str
) -> None:
    port, seen = server
    async with httpclient.public_only() as client:
        with pytest.raises(BlockedAddressError) as caught:
            await client.get(f"http://{host}:{port}/")

    assert seen == []
    assert caught.value.address is not None


async def test_allow_lets_a_local_receiver_in(server: tuple[int, list[str]]) -> None:
    port, _ = server
    async with Client().public_only(allow=LOOPBACK) as client:
        assert (await client.post(f"http://127.0.0.1:{port}/")).body == b"ok"


async def test_closing_a_guarded_clone_leaves_the_original_open(
    server: tuple[int, list[str]],
) -> None:
    port, _ = server
    async with Client() as plain:
        await plain.get(f"http://127.0.0.1:{port}/")
        async with plain.public_only(allow=LOOPBACK) as guarded:
            await guarded.get(f"http://127.0.0.1:{port}/")
        assert plain._client is not None and not plain._client.is_closed


async def test_the_address_checked_is_the_address_dialled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _resolve_to(monkeypatch, ["93.184.216.34"], ["127.0.0.1"])
    dialler = _Dialler()

    async with httpx2.AsyncClient(transport=PublicOnlyTransport(backend=dialler)) as client:
        with pytest.raises(httpx2.ConnectError):
            await client.get("http://hooks.test/")

    assert asked == ["hooks.test"]
    assert dialler.dialled == ["93.184.216.34"]


async def test_one_private_answer_refuses_the_name_and_good_ones_fall_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, ["1.1.1.1", "10.0.0.1"], ["1.1.1.1", "8.8.8.8"], [])
    dialler = _Dialler()

    async with httpx2.AsyncClient(transport=PublicOnlyTransport(backend=dialler)) as client:
        with pytest.raises(BlockedAddressError) as caught:
            await client.get("http://mixed.test/")
        assert caught.value.address == "10.0.0.1"
        assert "10.0.0.1" not in str(caught.value)
        assert dialler.dialled == []
        with pytest.raises(httpx2.ConnectError):
            await client.get("http://two.test/")
        assert dialler.dialled == ["1.1.1.1", "8.8.8.8"]
        with pytest.raises(httpx2.ConnectError, match="No address"):
            await client.get("http://none.test/")


async def test_a_redirect_to_a_private_address_is_refused(
    server: tuple[int, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port, seen = server
    client = httpclient.public_only(allow=["127.0.0.1/32"]).with_follow_redirects()
    async with client:
        with pytest.raises(BlockedAddressError):
            await client.get(f"http://127.0.0.1:{port}/to/http://127.0.0.2:{port}/")

    assert len(seen) == 1


async def test_environment_proxies_are_not_used(
    server: tuple[int, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port, seen = server
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    _resolve_to(monkeypatch, ["10.0.0.1"])

    async with httpclient.public_only() as client:
        with pytest.raises(BlockedAddressError):
            await client.get("http://hooks.test/")

    assert seen == []


async def test_host_header_keeps_the_name_and_the_connection_is_reused(
    server: tuple[int, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    port, seen = server
    asked = _resolve_to(monkeypatch, ["93.184.216.34"])

    class _ToLoopback(httpcore2.AutoBackend):
        async def connect_tcp(self, host: str, *args: Any, **kwargs: Any) -> Any:
            return await super().connect_tcp("127.0.0.1", *args, **kwargs)

    transport = PublicOnlyTransport(backend=_ToLoopback())
    async with httpx2.AsyncClient(transport=transport) as client:
        await client.get(f"http://hooks.test:{port}/")
        await client.get(f"http://hooks.test:{port}/")

    assert [f"host: hooks.test:{port}" in head.lower() for head in seen] == [True, True]
    assert asked == ["hooks.test"]


async def test_slow_dns_counts_towards_the_connect_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _never(*_: Any, **__: Any) -> list[Any]:
        await asyncio.Event().wait()
        return []

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", _never)
    async with httpclient.public_only().connect_timeout(0.05) as client:
        with pytest.raises(HttpConnectionError):
            await client.get("http://slow.test/")


async def test_a_refusal_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _resolve_to(monkeypatch, ["10.0.0.1"])
    async with httpclient.public_only().retry(3, backoff=0) as client:
        with pytest.raises(BlockedAddressError):
            await client.get("http://hooks.test/")
        with pytest.raises(BlockedAddressError):
            async with client.stream("GET", "http://hooks.test/"):
                pass

    assert len(asked) == 2


async def test_unix_sockets_are_refused() -> None:
    pool = PublicOnlyTransport()._pool  # no client option reaches a socket today
    with pytest.raises(BlockedAddressError):
        await pool._network_backend.connect_unix_socket("x.sock")
    await pool.aclose()


def test_a_custom_transport_and_bad_networks_are_refused() -> None:
    transport = httpx2.MockTransport(lambda _: httpx2.Response(200))
    with pytest.raises(ValueError, match="with_transport"):
        Client().public_only().with_transport(transport)
    with pytest.raises(ValueError, match="with_transport"):
        Client().with_transport(transport).public_only()
    with pytest.raises(TypeError):
        Client().public_only(allow="127.0.0.0/8")
    with pytest.raises(ValueError):
        Client().public_only(allow=["localhost"])
    Client().public_only().with_transport(None)


async def test_the_test_fake_still_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _resolve_to(monkeypatch, ["10.0.0.1"])
    app = App()
    with HttpFake().fake("*", HttpFake.response("faked")) as fake:
        async with app.scope(), httpclient.public_only() as client:
            assert (await client.get("http://10.0.0.1/")).body == b"faked"

    fake.assert_sent_count(1)
    assert asked == []


def test_every_httpcore_error_has_an_httpx_name() -> None:
    names = [n for n in dir(httpcore2) if n.endswith(("Error", "Timeout", "Exception"))]
    assert names and all(hasattr(httpx2, name) for name in names)
