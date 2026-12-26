"""What a pushed notification says, and the JSON that browsers get."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal
from urllib.parse import urlsplit

from karu._internal.json import encode_client_json
from karu.head.guard import guard_url
from karu.notification.types import NotificationError
from karu.strings.ids import ulid

if TYPE_CHECKING:
    from karu.urls.generator import Generator

__all__ = ["MAX_BYTES", "PushAction", "PushMessage", "Urgency"]

type Urgency = Literal["very-low", "low", "normal", "high"]

_URGENCIES = ("very-low", "low", "normal", "high")
_MAX_TTL = 28 * 86400  # what every push service accepts
# Push services take 4096 bytes. The header of the encryption takes 86, its end mark and tag 17.
MAX_BYTES: Final = 4096 - 86 - 17


def _check_text(value: Any, name: str, *, required: bool = False) -> None:
    if not isinstance(value, str):
        raise TypeError(f"PushMessage {name} must be a string, got {type(value).__name__}.")
    if required and not value.strip():
        raise ValueError(f"PushMessage {name} must not be empty.")


@dataclass(frozen=True, slots=True)
class PushAction:
    """A button below the notification, which opens ``url``. iPhones and iPads don't show it."""

    title: str
    url: str

    def __post_init__(self) -> None:
        _check_text(self.title, "action title", required=True)
        guard_url(self.url)


@dataclass(frozen=True, slots=True)
class PushMessage:
    """A notification for the devices of a user, which ``Notification.to_push()`` returns.

    ``url`` is the page of the app that a click opens. A later message with the same ``tag``
    takes the place of the earlier one, so that five messages of one chat show as one. ``badge``
    is the number on the app's icon, and 0 takes it away. ``ttl`` says for how many seconds the
    message is worth delivering to a device that is off.
    """

    title: str
    body: str = ""
    url: str = "/"
    tag: str = ""
    icon: str | None = None
    badge: int | None = None
    actions: tuple[PushAction, ...] = ()
    urgency: Urgency = "normal"
    ttl: int = 86400

    def __post_init__(self) -> None:
        _check_text(self.title, "title", required=True)
        _check_text(self.body, "body")
        _check_text(self.tag, "tag")
        guard_url(self.url)
        if self.icon is not None:
            guard_url(self.icon)
        if any(not isinstance(action, PushAction) for action in self.actions):
            raise TypeError("PushMessage actions must be PushAction objects.")
        if self.urgency not in _URGENCIES:
            raise ValueError(f"PushMessage urgency must be one of {_URGENCIES}: {self.urgency!r}.")
        if self.badge is not None and (type(self.badge) is not int or self.badge < 0):
            raise ValueError(f"PushMessage badge must be a number from 0: {self.badge!r}.")
        if type(self.ttl) is not int or not 0 <= self.ttl <= _MAX_TTL:
            raise ValueError(f"PushMessage ttl must be 0 to {_MAX_TTL} seconds: {self.ttl!r}.")

    def tagged(self) -> PushMessage:
        """Give it a tag of its own if it has none: sent again, it then replaces itself."""
        return self if self.tag else replace(self, tag=ulid())

    def to_json_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return {**data, "actions": list(data["actions"])}

    @classmethod
    def from_json_dict(cls, data: Mapping[str, Any]) -> PushMessage:
        actions = tuple(PushAction(**action) for action in data["actions"])
        values: dict[str, Any] = {**data, "actions": actions}
        return cls(**values)

    def encode(self, urls: Generator) -> bytes:
        """Return the message as Declarative Web Push, which Safari shows by itself.

        See https://w3c.github.io/push-api/#declarative-push-message. Safari takes only full
        addresses, and Karu's service worker opens only those of its own site.
        """
        notification: dict[str, Any] = {
            "title": self.title,
            "body": self.body,
            "navigate": _own_address(self.url, urls),
            "tag": self.tag,
        }
        if self.icon is not None:
            notification["icon"] = urls.to(self.icon)
        if self.actions:
            notification["actions"] = [
                {
                    "action": str(at),
                    "title": action.title,
                    "navigate": _own_address(action.url, urls),
                }
                for at, action in enumerate(self.actions)
            ]
        message: dict[str, Any] = {"web_push": 8030, "notification": notification}
        if self.badge is not None:
            # Safari 18 reads it inside the notification, and later ones next to it.
            message["app_badge"] = notification["app_badge"] = str(self.badge)
        encoded = encode_client_json(message)
        if len(encoded) > MAX_BYTES:
            raise NotificationError(
                f"The push message {self.title[:40]!r} has {len(encoded)} bytes, and push services "
                f"take {MAX_BYTES}. Shorten the body, and show the rest on the page it opens."
            )
        return encoded


def _own_address(url: str, urls: Generator) -> str:
    address = urls.to(url)
    if urlsplit(address)[:2] != urlsplit(urls.to("/"))[:2]:
        raise NotificationError(
            f"A push message can only open pages of this app, at {urls.to('/')}: {url!r}. Check "
            "APP_URL if this is one."
        )
    return address
