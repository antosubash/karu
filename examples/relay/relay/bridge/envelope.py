"""Bridge wire envelope: JSON body optionally sealed with AES-GCM bound to the channel (AAD)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from karu._internal.json import decode_json, encode_json_str
from karu.crypt import CryptError, Encrypter

__all__ = ["WIRE_DOMAIN", "Envelope", "WireCodec", "WireError"]

WIRE_DOMAIN = "relay-bridge"


class WireError(ValueError):
    """Raised when a bridge frame cannot be decoded or authenticated (fail closed)."""


@dataclass(frozen=True, slots=True)
class Envelope:
    """One fan-out event. ``seq`` is assigned atomically by the transport per channel."""

    channel: str
    event: str
    data: Any
    node: str
    origin: str | None = None
    ts: float = 0.0
    seq: int = 0
    meta: dict[str, Any] = field(default_factory=dict)

    def body(self) -> dict[str, Any]:
        return {
            "event": self.event,
            "data": self.data,
            "node": self.node,
            "origin": self.origin,
            "ts": self.ts,
            "meta": self.meta,
        }

    def to_frame(self) -> dict[str, Any]:
        """Client-facing JSON frame (what a WebSocket subscriber receives)."""
        return {
            "channel": self.channel,
            "event": self.event,
            "seq": self.seq,
            "node": self.node,
            "ts": self.ts,
            "data": self.data,
        }


class WireCodec:
    """Encodes envelopes for the transport; AAD binds ciphertext to its channel name."""

    def __init__(self, encrypter: Encrypter | None) -> None:
        self._enc = encrypter

    @property
    def sealed(self) -> bool:
        return self._enc is not None

    def encode(self, env: Envelope) -> str:
        raw = encode_json_str(env.body())
        if self._enc is None:
            return "p" + raw
        return "e" + self._enc.encrypt_string(raw, domain=WIRE_DOMAIN, aad=env.channel.encode())

    def decode(self, channel: str, seq: int, blob: str) -> Envelope:
        if not blob:
            raise WireError("empty frame")
        kind, rest = blob[0], blob[1:]
        if kind == "e":
            if self._enc is None:
                raise WireError("sealed frame but no APP_KEY configured")
            try:
                raw = self._enc.decrypt_string(rest, domain=WIRE_DOMAIN, aad=channel.encode())
            except CryptError as exc:
                raise WireError(f"frame failed authentication: {exc}") from exc
        elif kind == "p":
            if self._enc is not None:
                # Fail closed: a node that seals refuses plaintext injected into the bus.
                raise WireError("plaintext frame refused by a sealing node")
            raw = rest
        else:
            raise WireError(f"unknown frame kind {kind!r}")
        body = decode_json(raw)
        if not isinstance(body, dict):
            raise WireError("frame body must be an object")
        return Envelope(
            channel=channel,
            event=str(body.get("event", "")),
            data=body.get("data"),
            node=str(body.get("node", "")),
            origin=body.get("origin"),
            ts=float(body.get("ts") or 0.0),
            seq=seq,
            meta=dict(body.get("meta") or {}),
        )
