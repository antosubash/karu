"""``app.push``: the devices that take notifications, and sending to them."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Literal
from urllib.parse import urlsplit

from karu._internal.callables import await_if_needed
from karu._internal.errors import ConflictError
from karu._internal.scope import after_commit
from karu._internal.signing import sign_message
from karu.crypt.types import CryptError, MissingKeyError
from karu.httpclient.client import Client
from karu.httpclient.errors import BlockedAddressError, HttpConnectionError
from karu.httpclient.response import HttpResponse
from karu.notification.push._encryption import ServerKey, encrypt
from karu.notification.push.message import PushMessage
from karu.notification.push.store import Device, PushSubscription, SubscriptionStore
from karu.notification.types import NotificationError
from karu.reverb.access import user_key

__all__ = ["PushInterceptorFn", "PushManager", "SentPush"]

type _Outcome = Literal["delivered", "gone", "later", "refused"]

_TIMEOUT = 10.0
_MAX_ANSWER = 64 * 1024
_LOGIN_ENDED = "The login has ended meanwhile."
_UNREAL_DOMAINS = ("example.com", "example.net", "example.org", "localhost")
_UNREAL_ENDINGS = (".example", ".invalid", ".local", ".localhost", ".test")
_logger = logging.getLogger("karu.notification.push")


@dataclass(frozen=True, slots=True)
class SentPush:
    """A message on its way to the devices of the user with this key."""

    user_key: str
    message: PushMessage


type PushInterceptorFn = Callable[[SentPush], Any]


def _contact(app: Any) -> str | None:
    """How a push service can reach the app's owner; Apple refuses addresses that aren't real."""
    address = str(app.config.mail.from_address).strip()
    domain = address.rpartition("@")[2].lower()
    if "." in domain and domain not in _UNREAL_DOMAINS and not domain.endswith(_UNREAL_ENDINGS):
        return f"mailto:{address}"
    url = str(app.config.app.url)
    return url if url.startswith("https://") else None


class PushManager:
    """Stores the devices of users and sends to them. Turned on by ``PWA(push=...)``."""

    def __init__(self, app: Any) -> None:
        self._app = app
        self._store = SubscriptionStore(app)
        # Not app.http: it can have a transport of its own, which nothing checks.
        self._client = Client().public_only(hide_urls=True).timeout(_TIMEOUT)
        self.interceptor: PushInterceptorFn | None = None

    def set_interceptor(self, fn: PushInterceptorFn | None) -> None:
        """Install or clear a function that gets the messages instead (used by ``PushFake``)."""
        self.interceptor = fn

    @property
    def is_on(self) -> bool:
        runtime = self._app.pwa
        return runtime is not None and runtime.pwa.push is not None

    def _require_on(self) -> None:
        if not self.is_on:
            raise NotificationError(
                "Push notifications are off. Turn them on with Options(pwa=PWA(push=...)), which "
                "names the route that stores subscriptions."
            )

    @cached_property
    def _keys(self) -> dict[str, ServerKey]:
        """The app's key pairs by public key, the current one first."""
        if self._app.encrypter is None:
            raise MissingKeyError("Push notifications are signed with APP_KEY, which is not set.")
        secrets = self._app.encrypter.sign_keys(domain="push-vapid")
        return {key.public: key for key in map(ServerKey.derive, secrets)}

    @property
    def public_key(self) -> str:
        """What a browser needs as ``applicationServerKey`` to subscribe."""
        return next(iter(self._keys))

    async def subscribe(self, user: Any, data: PushSubscription | Mapping[str, Any]) -> str:
        """Store a device of ``user`` and return its id. Raises ``ValidationError``.

        ``data`` is what the browser's ``PushSubscription.toJSON()`` returns. Add the public key
        it was made with as ``key``, if that may be an earlier one of the app.

        In a request, the device is stored only if its login still counts afterwards, by the
        primary database. Raises ``ConflictError`` if a logout or a new password ended it.
        """
        from karu.auth._login import login_id, login_still_counts
        from karu.validation import ValidationError, validate

        self._require_on()
        if not isinstance(data, PushSubscription):
            data = await validate(PushSubscription, data, precognitive=False)
        key = data.key or self.public_key
        if key not in self._keys:
            raise ValidationError({"key": ["This key is not one of this app."]})
        if not await login_still_counts():  # leave alone what a newer login has stored
            raise ConflictError(_LOGIN_ENDED)
        owner, login = user_key(user), login_id()
        endpoint = data.endpoint.get_secret_value()

        async def confirm() -> bool:
            # The end of a login first ends it, then deletes its devices. So either that sees
            # the row, which is committed now, or this sees that the login has ended.
            if not await login_still_counts():
                await self._store.take_back(owner, endpoint, login)
                return False
            await self._store.drop_oldest(owner)
            return True

        try:
            device_id = await self._store.save(owner, data, key, login)
            confirmed = await await_if_needed(after_commit(confirm))
        except BaseException:  # also cancelled: nobody has checked the login
            with contextlib.suppress(Exception):
                await self._store.take_back(owner, endpoint, login)
            raise
        if confirmed is False:  # None: the caller's transaction has to commit first
            raise ConflictError(_LOGIN_ENDED)
        return device_id

    async def unsubscribe(self, user: Any, endpoint: str) -> bool:
        """Delete the device of ``user`` with this endpoint, and return whether there was one."""
        return await self._store.delete_endpoint(user_key(user), endpoint) > 0

    async def forget(self, user: Any) -> int:
        """Delete all devices of ``user``, for example when you delete or block the account.

        Call it after that change, or the user could add a device in between.
        """
        return await self.forget_key(user_key(user))

    async def forget_key(self, key: str, device_id: str | None = None) -> int:
        """Like ``forget()``, by ``user_key``, for all devices or for one."""
        if device_id is None:
            return await self._store.delete_all(key)
        return await self._store.delete(key, device_id)

    async def forget_login(self, login: str, *, keep: str | None = None) -> int:
        """For login code: delete the devices that a login stored, except the one ``keep``."""
        return await self._store.delete_login(login, keep=keep)

    async def deliver(
        self, key: str, message: PushMessage, *, only: Collection[str] | None = None
    ) -> tuple[int, list[str]]:
        """Send to the devices of the user with this key, or to ``only`` those.

        Returns how many got it, and the ids of those to try again later. Devices that no longer
        exist are deleted. No failure of one device keeps the others from getting the message.
        """
        self._require_on()
        content = message.encode(self._app.urls)
        if self.interceptor is not None:
            self.interceptor(SentPush(key, message))
            return 1, []
        devices = await self._store.devices(key)
        if only is not None:
            devices = [device for device in devices if device.id in only]
        outcomes = await asyncio.gather(*(self._send(d, content, message) for d in devices))
        found: dict[_Outcome, list[str]] = {}
        for device, outcome in zip(devices, outcomes, strict=True):
            found.setdefault(outcome, []).append(device.id)
        try:
            await self._store.delete(key, *found.get("gone", ()))
        except Exception as exc:  # raising would have the queue send the message again
            _logger.error("push devices that are gone were not deleted: %s", type(exc).__name__)
        return len(found.get("delivered", ())), found.get("later", [])

    async def _send(self, device: Device, content: bytes, message: PushMessage) -> _Outcome:
        """Send to one device. Its address and keys must not get into a log or an error.

        Never raises an ``Exception``, which would keep the message from the other devices and
        have the queue send it to all of them again.
        """
        host: str | None = None
        status = 0
        try:
            target = self._store.open(device)
            host = urlsplit(target["endpoint"]).hostname
            body = encrypt(content, p256dh=target["p256dh"], auth=target["auth"])
            headers = self._headers(device, target["endpoint"], message)
            async with (
                asyncio.timeout(_TIMEOUT),
                self._client.stream(
                    "POST", target["endpoint"], content=body, headers=headers
                ) as response,
            ):
                status = response.status
                await _skip_answer(response)
        except Exception as exc:
            if not status:  # else only the rest of the answer is missing
                return _failure(exc, device, host)
        return _outcome(status, host)

    def _headers(self, device: Device, endpoint: str, message: PushMessage) -> dict[str, str]:
        key = self._keys[device.server_key]
        # A device that is off gets only the latest message of a topic. The push service sees the
        # topic, so it doesn't tell the tag.
        topic = sign_message(
            self._app.encrypter.sign_keys(domain="push-topic"), message.tag.encode()
        )
        return {
            "Authorization": key.authorization(endpoint, _contact(self._app)),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(message.ttl),
            "Topic": topic[:32],
            "Urgency": message.urgency,
        }

    async def close(self) -> None:
        await self._client.close()


async def _skip_answer(response: HttpResponse) -> None:
    """Read a short answer, so that the connection can be used again, without decoding it."""
    size = 0
    async for part in response.raw.aiter_raw():
        size += len(part)
        if size > _MAX_ANSWER:
            return


def _failure(exc: Exception, device: Device, host: str | None) -> _Outcome:
    """What an error before the answer means. Its text can have the address in it."""
    kind = type(exc).__name__
    if isinstance(exc, CryptError | KeyError):
        _logger.error("push device %s needs a former APP_KEY: %s", device.id, kind)
        return "refused"
    if isinstance(exc, BlockedAddressError):
        _logger.warning("push refused: %s is not a public address", host)
        return "refused"
    if isinstance(exc, HttpConnectionError | TimeoutError):
        _logger.warning("push failed at %s: %s", host, kind)
        return "later"
    _logger.error("push refused: sending to %s raised %s", host, kind)
    return "refused"


def _outcome(status: int, host: str | None) -> _Outcome:
    if 200 <= status < 300:
        return "delivered"
    if status in (404, 410):
        return "gone"
    if status == 429 or status >= 500:
        _logger.warning("push failed at %s: status %d", host, status)
        return "later"
    _logger.error("push refused by %s: status %d", host, status)
    return "refused"
