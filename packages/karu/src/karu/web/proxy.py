"""Trusted proxy resolution, forwarded-header sanitization, and IP network helpers."""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from starlette.datastructures import MutableHeaders

from karu._internal.hostpattern import is_valid_host, parse_digits, parse_port

type IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network
type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

FORWARDED_HEADERS: tuple[str, ...] = (
    "forwarded",
    "x-forwarded-for",
    "x-forwarded-host",
    "x-forwarded-port",
    "x-forwarded-prefix",
    "x-forwarded-proto",
)

_RAW_FORWARDED_HEADERS = frozenset(name.encode() for name in FORWARDED_HEADERS)

_FORWARDED_PARAM_RE = re.compile(r'([A-Za-z]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;,\s]+))')

__all__ = [
    "FORWARDED_HEADERS",
    "Proxies",
    "ip_network",
    "parse_proxies",
]


def _parse_ip(value: str) -> IPAddress | None:
    cleaned = value.strip()
    if not cleaned:
        return None
    if cleaned.startswith("["):
        end = cleaned.find("]")
        if end == -1:
            return None
        cleaned = cleaned[1:end]
    elif cleaned.count(":") == 1:
        host, _, port = cleaned.partition(":")
        if parse_digits(port) is not None:
            cleaned = host
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


#: For the address of the connection, which comes from the server and not from a header.
_parse_peer = lru_cache(maxsize=1024)(_parse_ip)


def _parse_forwarded_header(raw: str) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    for part in raw.split(","):
        item: dict[str, str] = {}
        for match in _FORWARDED_PARAM_RE.finditer(part):
            key = match.group(1).lower()
            val = match.group(2) if match.group(2) is not None else match.group(3)
            item[key] = val.replace('\\"', '"').replace("\\\\", "\\")
        if item:
            entries.append(item)
    return entries


def _header_list(headers: MutableHeaders, name: str) -> list[str]:
    raw = ",".join(headers.getlist(name))
    return [token for part in raw.split(",") if (token := part.strip())]


def _parse_x_forwarded(headers: MutableHeaders) -> list[dict[str, str]]:
    """Read the ``X-Forwarded-*`` lists as one entry per hop, like ``Forwarded``.

    Proxies append, so the lists are lined up from the right. A single value goes for every hop,
    because a proxy that overwrites the header leaves only one.
    """
    lists = {
        key: _header_list(headers, f"x-forwarded-{key}") for key in ("for", "proto", "host", "port")
    }
    entries: list[dict[str, str]] = []
    for distance in range(len(lists["for"]) or 1, 0, -1):
        entry: dict[str, str] = {}
        for key, values in lists.items():
            if distance <= len(values):
                entry[key] = values[-distance]
            elif len(values) == 1:
                entry[key] = values[0]
        entries.append(entry)
    return entries


def _host_has_port(host: str) -> bool:
    if host.startswith("["):
        close = host.find("]")
        return close != -1 and host[close + 1 :].startswith(":")
    return ":" in host


def _apply_forwarded_port(host: str, raw_port: str, *, is_secure: bool) -> str:
    port = parse_port(raw_port)
    if port is None or port == (443 if is_secure else 80) or _host_has_port(host):
        return host
    candidate = f"{host}:{port}"
    return candidate if is_valid_host(candidate) else host


def ip_network(ip: str) -> str:
    """Normalize IPv4 to exact address and IPv6 to its /64 network prefix."""
    addr = _parse_ip(ip)
    if addr is None:
        return ip.strip()
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return str(addr.ipv4_mapped)
        prefix = ipaddress.IPv6Network((addr, 64), strict=False)
        return f"{prefix.network_address}/64"
    return str(addr)


@dataclass(frozen=True, slots=True)
class Proxies:
    """Immutable trusted-proxy matcher and forwarded-header processor."""

    networks: tuple[IPNetwork, ...] = ()
    trust_all: bool = False
    trusted_headers: frozenset[str] = frozenset()

    def with_headers(self, *headers: str) -> Proxies:
        """Return a copy trusting only the named forwarded headers (empty trusts all)."""
        allowed = frozenset(FORWARDED_HEADERS)
        selected: set[str] = set()
        for raw in headers:
            cleaned = raw.strip().lower()
            if not cleaned:
                continue
            if cleaned not in allowed:
                choices = ", ".join(FORWARDED_HEADERS)
                raise ValueError(
                    f"Unsupported trusted forwarded header: {raw!r}. Use one of: {choices}."
                )
            selected.add(cleaned)
        return Proxies(
            networks=self.networks,
            trust_all=self.trust_all,
            trusted_headers=frozenset(selected),
        )

    def is_trusted(self, client_addr: str) -> bool:
        """Return True when the immediate TCP peer is allowed to supply proxy headers."""
        if not client_addr:
            return False
        if self.trust_all:
            return True
        if not self.networks:
            return False
        addr = _parse_peer(client_addr)
        if addr is None:
            return False
        return any(addr in net for net in self.networks)

    def _is_hop_trusted(self, addr: IPAddress, peer: IPAddress | None) -> bool:
        if self.trust_all:
            return peer is not None and addr == peer
        return any(addr in net for net in self.networks)

    def _nearest_untrusted_hop(
        self, client_addr: str, entries: list[dict[str, str]]
    ) -> tuple[str, dict[str, str]]:
        """Walk the hops from the nearest proxy outwards; return (client IP, its entry).

        The entry is the last one a trusted proxy added. Anything further left was sent by the
        client and must not be believed.
        """
        peer = _parse_ip(client_addr)
        entry: dict[str, str] = {}
        for entry in reversed(entries):
            parsed = _parse_ip(entry.get("for", ""))
            if parsed is None:
                break
            if not self._is_hop_trusted(parsed, peer):
                return str(parsed), entry
        return str(peer) if peer is not None else client_addr, entry

    def apply_fast(
        self,
        client_addr: str,
        scheme: str,
        raw_headers: Any,
    ) -> tuple[str, bool, str] | None:
        """Zero-copy fast path when peer is untrusted and no forwarded headers are present."""
        if self.is_trusted(client_addr):
            return None
        raw_host_bytes: bytes | None = None
        for name, value in raw_headers:
            if name in _RAW_FORWARDED_HEADERS:
                return None
            if name == b"host" and raw_host_bytes is None:
                raw_host_bytes = value
        raw_host = raw_host_bytes.decode("latin-1").strip() if raw_host_bytes else ""
        is_secure = scheme == "https" or scheme.strip().lower() == "https"
        host = raw_host if _is_valid_host_cached(raw_host) else "localhost"
        return (_normalize_peer_cached(client_addr), is_secure, host)

    def apply(
        self,
        client_addr: str,
        scheme: str,
        headers: MutableHeaders,
    ) -> tuple[str, bool, str]:
        """Resolve (client_ip, is_secure, validated_host) and sanitize untrusted headers.

        ``Forwarded`` is read only without ``X-Forwarded-For``, ``-Proto`` and ``-Host``: a proxy
        that uses that family passes a client's own ``Forwarded`` header through untouched.
        """
        raw_host = headers.get("host", "").strip()
        is_secure = scheme.strip().lower() == "https"

        if not self.is_trusted(client_addr):
            if any(name in _RAW_FORWARDED_HEADERS for name, _ in headers.raw):
                for name in FORWARDED_HEADERS:
                    del headers[name]
            host = raw_host if _is_valid_host_cached(raw_host) else "localhost"
            return (_normalize_peer_cached(client_addr), is_secure, host)

        if self.trusted_headers:
            for name in FORWARDED_HEADERS:
                if name not in self.trusted_headers:
                    del headers[name]

        entries = _parse_x_forwarded(headers)
        if "forwarded" in headers and not any(entry.keys() - {"port"} for entry in entries):
            entries = _parse_forwarded_header(", ".join(headers.getlist("forwarded")))
        ip, entry = self._nearest_untrusted_hop(client_addr, entries)

        proto = entry.get("proto", "")
        if proto.lower() in ("http", "https"):
            is_secure = proto.lower() == "https"
        candidate = entry.get("host", "") or raw_host
        host = candidate if is_valid_host(candidate) else "localhost"

        if host != "localhost":
            host = _apply_forwarded_port(host, entry.get("port", ""), is_secure=is_secure)

        return (ip, is_secure, host)


_MAX_CACHED_PROXY_STR = 128


@lru_cache(maxsize=256)
def _is_valid_host_lru(host: str) -> bool:
    return is_valid_host(host)


def _is_valid_host_cached(host: str) -> bool:
    return _is_valid_host_lru(host) if len(host) <= _MAX_CACHED_PROXY_STR else is_valid_host(host)


@lru_cache(maxsize=256)
def _normalize_peer_lru(client_addr: str) -> str:
    peer = _parse_peer(client_addr)
    return str(peer) if peer is not None else client_addr


def _normalize_peer_cached(client_addr: str) -> str:
    if len(client_addr) <= _MAX_CACHED_PROXY_STR:
        return _normalize_peer_lru(client_addr)
    peer = _parse_peer(client_addr)
    return str(peer) if peer is not None else client_addr


def parse_proxies(*proxies: str) -> Proxies:
    """Parse TRUSTED_PROXIES entries ('*', IPs, or CIDRs) into a Proxies matcher."""
    networks: list[IPNetwork] = []
    trust_all = False
    for entry in proxies:
        cleaned = entry.strip()
        if not cleaned:
            continue
        if cleaned == "*":
            trust_all = True
            continue
        try:
            net = ipaddress.ip_network(cleaned, strict=False)
        except ValueError as exc:
            raise ValueError(f"Invalid trusted proxy entry: {entry!r}") from exc
        networks.append(net)
    return Proxies(networks=tuple(networks), trust_all=trust_all)
