"""The table of push subscriptions: which devices of which user take notifications."""

from __future__ import annotations

from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Annotated, Any
from urllib.parse import urlsplit

from pydantic import AfterValidator, BaseModel, ConfigDict

from karu._internal.json import SecretStr
from karu._internal.signing import sign_message
from karu._internal.strings import validate_sql_identifier
from karu.crypt.types import MissingKeyError
from karu.dates import now
from karu.notification.push._encryption import decode_base64url, parse_point
from karu.strings.ids import ulid

if TYPE_CHECKING:
    from karu.db.query import Query

__all__ = [
    "MAX_DEVICES",
    "Device",
    "PushSubscription",
    "SubscriptionStore",
    "create_push_subscriptions_table",
    "push_subscriptions_migration",
]

MAX_DEVICES = 10
"""How many devices one user can have. One more takes the place of the one unused for longest."""

_DOMAIN = "push"
_MAX_ENDPOINT = 2048


def _endpoint(value: SecretStr) -> SecretStr:
    import httpx2

    text = value.get_secret_value()
    try:
        url = urlsplit(text)
        fits = url.scheme == "https" and bool(url.hostname) and "@" not in url.netloc
        _ = url.port  # raises for one that can't be
        httpx2.URL(text)  # the client is stricter
    except (ValueError, httpx2.InvalidURL):
        fits = False
    if not fits or len(text) > _MAX_ENDPOINT or not text.isascii() or not text.isprintable():
        raise ValueError("must be an https address without a user name")
    if " " in text or "\\" in text or "#" in text:
        raise ValueError("must be an https address without a user name")
    return value


def _p256dh(value: SecretStr) -> SecretStr:
    parse_point(decode_base64url(value.get_secret_value()))
    return value


def _auth(value: SecretStr) -> SecretStr:
    if len(decode_base64url(value.get_secret_value())) != 16:
        raise ValueError("must be 16 bytes")
    return value


class _Keys(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    p256dh: Annotated[SecretStr, AfterValidator(_p256dh)]
    auth: Annotated[SecretStr, AfterValidator(_auth)]


class PushSubscription(BaseModel):
    """What a browser's ``PushSubscription.toJSON()`` has, and the server key it was made with.

    Whoever knows these values can send to the device, so they are secrets.
    """

    model_config = ConfigDict(hide_input_in_errors=True)

    endpoint: Annotated[SecretStr, AfterValidator(_endpoint)]
    keys: _Keys
    key: str | None = None


async def create_push_subscriptions_table(
    schema: Any, *, table: str = "push_subscriptions"
) -> None:
    """Create the table that the ``push`` channel sends to."""
    from karu.db.dialect import validate_identifier

    name = validate_identifier(table)
    if await schema.has_table(name):
        return

    def _columns(bp: Any) -> None:
        bp.string("id", 26).primary()
        bp.string("user_key", 64)
        bp.string("endpoint_hash", 64).unique()
        bp.text("subscription")
        bp.string("server_key", 100)
        bp.string("login", 64).nullable().index()  # which login stored it, to end with that
        bp.timestamps_tz()
        bp.index(("user_key", "updated_at"))

    await schema.create(name, _columns)


def push_subscriptions_migration(
    *,
    name: str = "0000_create_push_subscriptions_table",
    table: str = "push_subscriptions",
) -> Any:
    """Return a forward-only ``Migration`` that creates the ``push_subscriptions`` table."""
    from karu.db.dialect import validate_identifier
    from karu.migrate import Migration

    tbl = validate_identifier(table)

    async def _up(schema: Any) -> None:
        await create_push_subscriptions_table(schema, table=tbl)

    return Migration(name=name, up=_up)


@dataclass(frozen=True, slots=True)
class Device:
    """A stored subscription, still encrypted."""

    id: str
    server_key: str
    sealed: str = field(repr=False)


class SubscriptionStore:
    """Reads and writes the table.

    Only ``save()`` and ``delete_login()`` reach rows of more than one user.
    """

    def __init__(self, app: Any, table: str = "push_subscriptions") -> None:
        self._app = app
        self._table = validate_sql_identifier(table, label="push subscriptions table identifier")

    def _encrypter(self) -> Any:
        if self._app.encrypter is None:
            raise MissingKeyError(
                "Push subscriptions are encrypted with APP_KEY, which is not set."
            )
        return self._app.encrypter

    def _query(self) -> Query:
        # A device that was logged out must not get anything more, so never ask a replica.
        return self._app.db.table(self._table).use_writer()

    def _of(self, user_key: str) -> Query:
        return self._query().where("user_key", user_key)

    def _migration_hint(self) -> AbstractContextManager[None]:
        from karu.db.errors import missing_table_hint

        return missing_table_hint(
            (self._table,),
            f"The table {self._table} is missing. Add karu.notification."
            "push_subscriptions_migration() to your migrations, and run `migrate`.",
        )

    def _hashes(self, endpoint: str) -> list[str]:
        """Find an endpoint by these, the current one first, also after ``APP_KEY`` changed."""
        keys = self._encrypter().sign_keys(domain="push-endpoint")
        return [sign_message((key,), endpoint.encode()) for key in keys]

    def open(self, device: Device) -> dict[str, str]:
        """Decrypt the endpoint and keys."""
        return self._encrypter().decrypt(device.sealed, domain=_DOMAIN)

    async def save(
        self,
        user_key: str,
        subscription: PushSubscription,
        server_key: str,
        login: str | None = None,
    ) -> str:
        """Store the device for this user, whoever had it before, and return its id."""
        endpoint = subscription.endpoint.get_secret_value()
        content = {
            "endpoint": endpoint,
            "p256dh": subscription.keys.p256dh.get_secret_value(),
            "auth": subscription.keys.auth.get_secret_value(),
        }
        current, *former = self._hashes(endpoint)
        moment = now()
        row = {
            "id": ulid(),
            "user_key": user_key,
            "endpoint_hash": current,
            "subscription": self._encrypter().encrypt(content, domain=_DOMAIN),
            "server_key": server_key,
            "login": login,
            "created_at": moment,
            "updated_at": moment,
        }
        with self._migration_hint():
            async with self._app.db.transaction():
                if former:
                    await self._query().where_in("endpoint_hash", former).delete()
                # A known device keeps its id, which its cookie has.
                changed = ("user_key", "subscription", "server_key", "login", "updated_at")
                table = self._app.db.table(self._table)
                stored = await table.upsert(
                    [row], ("endpoint_hash",), update_cols=changed, returning=("id",)
                )
        return stored.rows[0]["id"]

    async def drop_oldest(self, user_key: str) -> None:
        """Keep ``MAX_DEVICES``. After ``save()`` has committed, so that the last one sees all."""
        newest = self._of(user_key).order_by("updated_at", "desc").order_by("id", "desc")
        ids = await newest.limit(MAX_DEVICES + 50).pluck("id")
        if extra := ids[MAX_DEVICES:]:
            await self._of(user_key).where_in("id", extra).delete()

    async def devices(self, user_key: str) -> list[Device]:
        with self._migration_hint():
            rows = await self._of(user_key).order_by("id").get()
        return [Device(row["id"], row["server_key"], row["subscription"]) for row in rows]

    async def delete(self, user_key: str, *ids: str) -> int:
        if not ids:
            return 0
        with self._migration_hint():
            return await self._of(user_key).where_in("id", ids).delete()

    async def delete_endpoint(self, user_key: str, endpoint: str) -> int:
        with self._migration_hint():
            return await self._at(user_key, endpoint).delete()

    async def take_back(self, user_key: str, endpoint: str, login: str | None) -> None:
        """Undo ``save()``, unless another login has stored the device since."""
        found = self._at(user_key, endpoint)
        own = found.where_null("login") if login is None else found.where("login", login)
        with self._migration_hint():
            await own.delete()

    def _at(self, user_key: str, endpoint: str) -> Query:
        return self._of(user_key).where_in("endpoint_hash", self._hashes(endpoint))

    async def delete_login(self, login: str, *, keep: str | None = None) -> int:
        """Delete what this login stored, but not the device ``keep``."""
        found = self._query().where("login", login)
        with self._migration_hint():
            return await (found if keep is None else found.where("id", "!=", keep)).delete()

    async def delete_all(self, user_key: str) -> int:
        with self._migration_hint():
            return await self._of(user_key).delete()
