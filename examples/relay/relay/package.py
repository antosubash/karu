"""``RelayPackage``: the application feature package (parent of ``BridgePackage``).

``Registrar.packages()`` runs the parent's ``register`` first and then its children; both
grab the *same* ``Bridge`` through ``karu.builder`` regardless of that order.
"""

from __future__ import annotations

from karu import Registrar, builder
from relay.auth import register_channel_authorizers
from relay.bridge import Bridge, BridgePackage
from relay.chat import MessagePosted, queue_webhooks
from relay.commands import DigestCommand, UserCommand
from relay.digest import register_schedule
from relay.jobs import DeliverWebhook
from relay.migrations import MIGRATIONS
from relay.models import Message, Room, User

__all__ = ["RelayPackage"]


class RelayPackage:
    def register(self, r: Registrar) -> None:
        r.packages(BridgePackage())
        register_channel_authorizers(builder(r, Bridge))
        r.migrations(*MIGRATIONS)
        r.jobs(DeliverWebhook)
        r.listen(MessagePosted, queue_webhooks, after_commit=True, name="relay.webhooks")
        r.schedule(register_schedule)
        r.commands(UserCommand(), DigestCommand())
        r.morphs({"user": User, "room": Room, "message": Message})
