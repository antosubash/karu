"""Application console commands (``relay:nodes`` lives in the bridge package)."""

from __future__ import annotations

from karu import db, model
from karu.console import ConsoleContext
from relay.auth import issue_token
from relay.digest import send_offline_digests
from relay.models import Room, User

__all__ = ["DigestCommand", "UserCommand"]


class UserCommand:
    name = "relay:user"
    description = "Create a user (and optionally join rooms); prints a fresh API token."
    usage = "relay:user <name> <email> [--room=<slug>]..."

    async def handle(self, c: ConsoleContext) -> int:
        positional = [a for a in c.args if not a.startswith("--")]
        if len(positional) != 2:
            c.error(f"usage: {self.usage}")
            return 1
        name, email = positional
        raw, hashed = issue_token()
        user = await model.query(User).where("email", email.lower()).first()
        if user is None:
            user = await model.create(
                User, {"name": name, "email": email.lower(), "api_token_hash": hashed}
            )
        else:
            user = await model.update(user, {"api_token_hash": hashed})
        for arg in c.args:
            if not arg.startswith("--room="):
                continue
            slug = arg.split("=", 1)[1]
            room = await model.query(Room).where("slug", slug).first()
            if room is None:
                room = await model.create(Room, {"slug": slug, "name": slug, "owner_id": user.id})
            exists = (
                await db.table("room_user")
                .where("room_id", room.id)
                .where("user_id", user.id)
                .exists()
            )
            if not exists:
                await db.table("room_user").insert({"room_id": room.id, "user_id": user.id})
        c.echo_raw(f"{user.id} {raw}\n")
        return 0


class DigestCommand:
    name = "relay:digest"
    description = "Send offline digests now (the scheduler runs this every 15 minutes)."

    async def handle(self, c: ConsoleContext) -> int:
        sent = await send_offline_digests()
        c.info(f"Sent {sent} digest(s).")
        return 0
