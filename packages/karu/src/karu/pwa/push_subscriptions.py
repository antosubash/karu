"""Handlers that store and delete the browser's push subscription, for a signed-in user.

Register them behind ``Authenticate()``, in a group with the session and ``ValidateCSRFToken()``::

    router.singleton("push-subscriptions", push_subscriptions, only=("store", "destroy"))
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from karu._internal.auth_cookies import queue_auth_cookie
from karu._internal.json import SecretStr
from karu.auth.via import require_user
from karu.notification.push import PushSubscription
from karu.pwa.push_devices import PushDevice, device_cookie, forgotten_cookie, read_device
from karu.reverb.access import user_key
from karu.validation import validate_request
from karu.web.request import Request
from karu.web.response import Response, no_content

__all__ = ["destroy", "store"]


class _NewSubscription(PushSubscription):
    renew: bool = False  # sent by the script on its own, not because someone asked for it


class _OldSubscription(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    endpoint: SecretStr


async def store(request: Request) -> Response:
    """Send the user's notifications to this browser from now on.

    Answers 409 when the login ended while the request was on its way. The cookies are queued, so
    that they are dropped with a session that another request has destroyed.
    """
    owner, app = require_user(), request.app
    form = await validate_request(request, _NewSubscription)
    key, former = user_key(owner), read_device(request)
    if form.renew and (former is None or former.user_key != key):
        # Someone else turned it on here, so this user hasn't agreed to it.
        if former is not None:
            await app.push.forget_key(former.user_key, former.id)
        queue_auth_cookie(forgotten_cookie(app))
        return no_content()
    device = PushDevice(await app.push.subscribe(owner, form), key)
    if former is not None and former != device:
        await app.push.forget_key(former.user_key, former.id)
    queue_auth_cookie(device_cookie(app, device))
    return no_content()


async def destroy(request: Request) -> Response:
    """Send nothing more to this browser."""
    owner = require_user()
    form = await validate_request(request, _OldSubscription)
    await request.app.push.unsubscribe(owner, form.endpoint.get_secret_value())
    queue_auth_cookie(forgotten_cookie(request.app))
    return no_content()
