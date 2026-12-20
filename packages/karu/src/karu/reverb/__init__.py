"""In-process per-App WebSocket channel hub (Karu Reverb v0.1.0)."""

from __future__ import annotations

import inspect
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

__all__ = ["ChannelAuthFn", "ChannelHub", "ChannelMember", "Reverb"]

type ChannelAuthResult = bool | Mapping[str, Any]
type ChannelAuthFn = Callable[..., ChannelAuthResult | Awaitable[ChannelAuthResult]]

_TOKEN_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}|\*")
_RESTRICTED_PREFIXES = ("private-", "presence-")


@dataclass(frozen=True, slots=True)
class ChannelMember:
    """Presence roster record attached to a subscribed WebSocket connection."""

    id: str
    info: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "info": dict(self.info)}


def _compile_channel_pattern(pattern: str) -> re.Pattern[str]:
    parts: list[str] = ["^"]
    pos = 0
    for match in _TOKEN_RE.finditer(pattern):
        parts.append(re.escape(pattern[pos : match.start()]))
        param = match.group(1)
        if param is not None:
            parts.append(f"(?P<{param}>[^.]+)")
        else:
            parts.append(".*")
        pos = match.end()
    parts.append(re.escape(pattern[pos:]))
    parts.append("$")
    return re.compile("".join(parts))


def _invoke_authorizer(
    fn: ChannelAuthFn,
    ws: Any,
    params: dict[str, str],
) -> ChannelAuthResult | Awaitable[ChannelAuthResult]:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(ws, **params)
    sig_params = list(sig.parameters.values())
    if not sig_params:
        return fn()
    if len(sig_params) == 1:
        return fn(ws)
    has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig_params)
    if has_var_kw:
        return fn(ws, **params)
    kw_names = {
        p.name
        for p in sig_params[1:]
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    if params and set(params).issubset(kw_names):
        return fn(ws, **params)
    return fn(ws, *params.values())


class ChannelHub:
    """Zero-global-state in-process pub/sub hub for WebSocket channels and presence."""

    def __init__(self) -> None:
        self._authorizers: list[tuple[str, re.Pattern[str], ChannelAuthFn]] = []
        self._channels: dict[str, dict[int, tuple[Any, ChannelMember | None]]] = {}
        self._ws_channels: dict[int, set[str]] = {}

    def authorize(self, channel_pattern: str, fn: ChannelAuthFn) -> None:
        """Register a sync or async authorization callback for channels matching pattern."""
        if not channel_pattern or not channel_pattern.strip():
            raise ValueError("Channel pattern must be a non-empty string.")
        cleaned = channel_pattern.strip()
        self._authorizers.append((cleaned, _compile_channel_pattern(cleaned), fn))

    async def can_subscribe(self, channel: str, ws: Any) -> bool | dict[str, Any]:
        """Evaluate registered authorizers for ``channel``; private/presence fail closed."""
        for _raw, regex, fn in self._authorizers:
            match = regex.match(channel)
            if match is None:
                continue
            outcome = _invoke_authorizer(fn, ws, match.groupdict())
            if inspect.isawaitable(outcome):
                outcome = await outcome
            if isinstance(outcome, Mapping):
                return dict(outcome)
            return bool(outcome)
        return not channel.startswith(_RESTRICTED_PREFIXES)

    def subscribe(
        self,
        channel: str,
        ws: Any,
        *,
        member: ChannelMember | None = None,
    ) -> None:
        """Subscribe ``ws`` to ``channel``, optionally recording presence ``member`` metadata."""
        ws_id = id(ws)
        subs = self._channels.setdefault(channel, {})
        subs[ws_id] = (ws, member)
        self._ws_channels.setdefault(ws_id, set()).add(channel)

    def unsubscribe(self, channel: str, ws: Any) -> None:
        """Remove ``ws`` from ``channel`` and prune empty channel registries."""
        ws_id = id(ws)
        subs = self._channels.get(channel)
        if subs is not None:
            subs.pop(ws_id, None)
            if not subs:
                del self._channels[channel]
        joined = self._ws_channels.get(ws_id)
        if joined is not None:
            joined.discard(channel)
            if not joined:
                del self._ws_channels[ws_id]

    def disconnect(self, ws: Any) -> None:
        """Remove ``ws`` from every channel it is currently subscribed to."""
        ws_id = id(ws)
        joined = self._ws_channels.pop(ws_id, None)
        if not joined:
            return
        for channel in joined:
            subs = self._channels.get(channel)
            if subs is not None:
                subs.pop(ws_id, None)
                if not subs:
                    del self._channels[channel]

    async def broadcast(
        self,
        channel: str,
        event: str,
        data: Any = None,
        *,
        exclude: Any = None,
    ) -> int:
        """Broadcast a JSON event envelope to subscribers and prune dead sockets on send error."""
        subs = self._channels.get(channel)
        if not subs:
            return 0
        if exclude is None:
            excluded_ids: set[int] = set()
        elif isinstance(exclude, (set, frozenset, list, tuple)):
            excluded_ids = {id(item) for item in exclude}
        else:
            excluded_ids = {id(exclude)}
        payload = {"channel": channel, "event": event, "data": data}
        dead: list[Any] = []
        sent = 0
        for ws_id, (ws, _member) in list(subs.items()):
            if ws_id in excluded_ids:
                continue
            try:
                await ws.send_json(payload)
                sent += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.disconnect(ws)
        return sent

    def members(self, channel: str) -> list[ChannelMember]:
        """Return unique presence members currently subscribed to ``channel``."""
        subs = self._channels.get(channel)
        if not subs:
            return []
        seen: dict[str, ChannelMember] = {}
        for _ws, member in subs.values():
            if member is not None and member.id not in seen:
                seen[member.id] = member
        return list(seen.values())

    def channels(self) -> list[str]:
        """Return sorted names of channels with at least one active subscriber."""
        return sorted(self._channels)

    def connection_count(self, channel: str | None = None) -> int:
        """Return active socket count for ``channel``, or total unique sockets if omitted."""
        if channel is None:
            return len(self._ws_channels)
        subs = self._channels.get(channel)
        return len(subs) if subs is not None else 0


class Reverb(ChannelHub):
    """Per-App in-process Reverb hub facade (multi-node distributed Reverb is v0.2.0+)."""

    @property
    def hub(self) -> ChannelHub:
        return self
