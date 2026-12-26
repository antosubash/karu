"""The transport behind ``Client.public_only()``: connect to public addresses only.

The check runs where the connection is opened, on the addresses that are then dialled, so a
redirect or a name whose answer changes can't get around it. The URL, ``Host`` header and TLS
server name keep the hostname.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import AsyncIterable, AsyncIterator, Generator, Iterable
from typing import cast

import httpcore2
import httpx2

from karu.httpclient.errors import BlockedAddressError

__all__ = ["IPNetwork", "PublicOnlyTransport", "allowed_networks", "is_public"]

type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
type IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_GLOBAL_UNICAST_V6 = ipaddress.ip_network("2000::/3")
# Not public, although some Python versions call parts of these global.
_NEVER_PUBLIC = tuple(
    ipaddress.ip_network(network)
    for network in (
        "192.0.0.0/24",  # IETF protocol assignments
        "192.88.99.0/24",  # 6to4 relays
        "168.63.129.16/32",  # Azure's platform address
        "2001::/23",  # Teredo and other IETF assignments
        "2002::/16",  # 6to4, which carries an IPv4 address
        "3fff::/20",  # documentation
    )
)


def allowed_networks(allow: Iterable[str | IPNetwork]) -> tuple[IPNetwork, ...]:
    """Parse ``allow``. Only networks: allowing a hostname would mean trusting its DNS."""
    if isinstance(allow, str):
        raise TypeError("allow takes a list of networks, not one string.")
    return tuple(ipaddress.ip_network(network) for network in allow)


def _embedded_ipv4(address: IPAddress) -> IPAddress:
    """The IPv4 address that an IPv4-mapped or NAT64 address leads to."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return address.ipv4_mapped
        if address in _NAT64:
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def is_public(address: IPAddress, allow: tuple[IPNetwork, ...] = ()) -> bool:
    """True when ``address`` is on the public internet, or in one of the ``allow`` networks."""
    address = _embedded_ipv4(address)
    if any(address in network for network in allow):
        return True
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address not in _GLOBAL_UNICAST_V6:
        return False
    return not any(address in network for network in _NEVER_PUBLIC)


class _PublicOnlyBackend(httpcore2.AsyncNetworkBackend):
    """Resolve a name once, check every answer, and dial one of the addresses checked."""

    def __init__(
        self, allow: tuple[IPNetwork, ...], inner: httpcore2.AsyncNetworkBackend | None = None
    ) -> None:
        self._allow = allow
        self._inner = inner or httpcore2.AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        try:
            async with asyncio.timeout(timeout) as deadline:
                addresses = await self._resolve(host, port)
                for index, address in enumerate(addresses):
                    remaining = deadline.when()
                    if remaining is not None:  # so that one dead address leaves time for the rest
                        remaining -= asyncio.get_running_loop().time()
                        remaining /= len(addresses) - index
                    try:
                        return await self._inner.connect_tcp(
                            str(address), port, remaining, local_address, socket_options
                        )
                    except (httpcore2.ConnectError, httpcore2.ConnectTimeout):
                        if index == len(addresses) - 1:
                            raise
        except TimeoutError as exc:
            raise httpcore2.ConnectTimeout(f"Timed out connecting to {host}.") from exc
        raise httpcore2.ConnectError(f"No address found for {host}.")

    async def _resolve(self, host: str, port: int) -> list[IPAddress]:
        loop = asyncio.get_running_loop()
        try:
            answers = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(ipaddress.ip_address(a[4][0]) for a in answers))
        except (OSError, ValueError) as exc:  # ValueError covers a name that can't be encoded
            raise httpcore2.ConnectError(f"Cannot resolve {host}: {exc}") from exc
        for address in addresses:
            if not is_public(address, self._allow):
                raise BlockedAddressError(host, str(address))
        return addresses

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore2.SOCKET_OPTION] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        raise BlockedAddressError(path, None)

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


@contextlib.contextmanager
def _as_httpx_errors() -> Generator[None]:
    """Raise ``httpcore2``'s errors as the ``httpx2`` errors of the same names."""
    try:
        yield
    except Exception as exc:
        for kind in type(exc).__mro__:
            if kind.__module__.startswith("httpcore2") and hasattr(httpx2, kind.__name__):
                raise getattr(httpx2, kind.__name__)(str(exc)) from exc
        raise


class _ResponseStream(httpx2.AsyncByteStream):
    def __init__(self, stream: AsyncIterable[bytes]) -> None:
        self._stream = stream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _as_httpx_errors():
            async for part in self._stream:
                yield part

    async def aclose(self) -> None:
        close = getattr(self._stream, "aclose", None)
        if close is not None:
            await close()


class PublicOnlyTransport(httpx2.AsyncBaseTransport):
    """An ``httpx2`` transport with its own connection pool and no proxies.

    ``httpx2.AsyncHTTPTransport`` takes no network backend, so this owns the ``httpcore2`` pool.
    """

    def __init__(
        self,
        allow: tuple[IPNetwork, ...] = (),
        *,
        hide_urls: bool = False,
        backend: httpcore2.AsyncNetworkBackend | None = None,
    ) -> None:
        self._hide_urls = hide_urls
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=httpx2.create_ssl_context(),
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
            network_backend=_PublicOnlyBackend(allow, backend),
        )

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if not isinstance(request.stream, httpx2.AsyncByteStream):
            raise TypeError("An async client needs an async request body.")
        outgoing = httpcore2.Request(
            method=request.method,
            url=httpcore2.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        if self._hide_urls:  # httpx2 logs the address of the request once it has the answer
            request.url = request.url.copy_with(raw_path=b"/")
        with _as_httpx_errors():
            response = await self._pool.handle_async_request(outgoing)
        return httpx2.Response(
            response.status,
            headers=response.headers,
            stream=_ResponseStream(cast(AsyncIterable[bytes], response.stream)),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()
