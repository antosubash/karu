"""The table of API tokens: hashes, with scopes, an expiry and optionally a user they act for."""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from karu._internal.scope import current_unit
from karu.auth.contracts import Users
from karu.auth.token_scopes import ApiToken, checked_scopes
from karu.auth.via import AUTH_TOKEN_SCOPE_KEY, principal_id
from karu.dates import now
from karu.dates import parse as parse_date
from karu.db.dialect import validate_identifier
from karu.db.errors import DBError, missing_table_hint
from karu.strings.ids import ulid
from karu.web.request import Request

if TYPE_CHECKING:
    from karu.db.connection import DB
    from karu.db.query import Query
    from karu.schema.blueprint import Blueprint
    from karu.schema.runner import Schema

__all__ = ["ApiTokens", "NewApiToken", "create_api_tokens_table"]

_UNSET: Any = object()
_MAX_NAME = 255
_SEEN_EVERY = timedelta(minutes=1)
_logger = logging.getLogger("karu.auth")


@dataclass(frozen=True, slots=True)
class NewApiToken:
    """A token that was just made. ``plain_text`` can't be read again, so show it now."""

    token: ApiToken
    plain_text: str = field(repr=False)


def _from_row(row: Mapping[str, Any]) -> ApiToken:
    user_id = row.get("user_id")
    return ApiToken(
        id=row["id"],
        name=row["name"],
        scopes=tuple(row["scopes"].split()),
        # PostgreSQL returns a UUID object, SQLite its text.
        user_id=str(user_id) if isinstance(user_id, UUID) else user_id,
        created_at=parse_date(row["created_at"]),
        expires_at=_optional_date(row["expires_at"]),
        last_used_at=_optional_date(row["last_used_at"]),
    )


def _optional_date(value: Any) -> datetime | None:
    return None if value is None else parse_date(value)


def _hash(plain_text: str) -> str:
    # A random secret of 256 bits can't be guessed from its hash, so no slow hash is needed.
    return hashlib.sha256(plain_text.encode()).hexdigest()


async def create_api_tokens_table(
    schema: Schema,
    *,
    users_table: str | None = None,
    user_key: Literal["id", "uuid", "ulid"] = "id",
    table: str = "api_tokens",
) -> None:
    """Create the table of ``ApiTokens``.

    With ``users_table``, tokens can belong to a user, and deleting the user deletes them.
    ``user_key`` is the kind of that table's ``id``.
    """
    name = validate_identifier(table)

    def _columns(t: Blueprint) -> None:
        # Not t.id(): before Karu 0.0.8, SQLite gave the id of a revoked token to the next one.
        t.ulid("id").primary()
        if users_table is not None:
            kinds = {"id": t.foreign_id, "uuid": t.uuid, "ulid": t.ulid}
            owner = kinds[user_key]("user_id").nullable().index()
            # Not only tidy: in older tables, SQLite gives the id of a deleted user to the next one.
            owner.constrained(users_table, on_delete="cascade")
        t.string("name")
        t.string("token_hash", 64).unique()
        t.text("scopes")
        t.timestamp_tz("expires_at").nullable().index()
        t.timestamp_tz("last_used_at").nullable()
        t.timestamp_tz("created_at")

    await schema.create(name, _columns)


@dataclass(frozen=True, slots=True)
class _TokenUserJoinSpec:
    """Pre-built Core LEFT JOIN query fetching an API token and its ``ModelUsers`` row at once."""

    model_spec: Any
    stmt: Any
    user_cols: tuple[tuple[str, str], ...]
    pk_alias: str


_TOKEN_COL_NAMES = ("id", "name", "scopes", "user_id", "created_at", "expires_at", "last_used_at")


def _build_token_user_join(table_name: str, users: Any, db: DB) -> _TokenUserJoinSpec | None:
    """Return a single-query Core join spec for simple ``ModelUsers`` models, or ``None``."""
    from karu.auth.users import ModelUsers

    if not isinstance(users, ModelUsers):
        return None
    try:
        if users._resolve_db() is not db:
            return None
    except Exception:
        return None

    import sqlalchemy as sa

    from karu.orm._records import single_table_spec

    model_spec = single_table_spec(users.model)
    if model_spec is None:
        return None

    tok_table = sa.table(
        table_name,
        *(sa.column(name) for name in _TOKEN_COL_NAMES),
        sa.column("token_hash"),
    )

    select_cols: list[Any] = [
        tok_table.c[name].label(f"__karu_t_{name}") for name in _TOKEN_COL_NAMES
    ]
    user_cols: list[tuple[str, str]] = []
    pk_alias = ""
    for attr_key, col in model_spec.columns:
        alias = f"__karu_u_{attr_key}"
        select_cols.append(col.label(alias))
        user_cols.append((attr_key, alias))
        if col is model_spec.pk_col:
            pk_alias = alias

    if not pk_alias:
        return None

    stmt = (
        sa.select(*select_cols)
        .select_from(
            tok_table.outerjoin(model_spec.table, model_spec.pk_col == tok_table.c.user_id)
        )
        .where(tok_table.c.token_hash == sa.bindparam("token_hash"))
        .limit(1)
    )
    return _TokenUserJoinSpec(
        model_spec=model_spec,
        stmt=stmt,
        user_cols=tuple(user_cols),
        pk_alias=pk_alias,
    )


def _hydrate_user(spec: _TokenUserJoinSpec, row: Mapping[str, Any]) -> Any:
    """Hydrate a detached ORM user instance from a Core row mapping without an AsyncSession."""
    from karu.orm._records import hydrate_detached

    return hydrate_detached(spec.model_spec, row, spec.user_cols)


class ApiTokens:
    """Creates, finds and revokes API tokens. ``app.api_tokens`` is the one for the app's users."""

    def __init__(
        self, db: DB, users: Users[Any] | None = None, *, table: str = "api_tokens"
    ) -> None:
        self._db = db
        self._users = users
        self._table = validate_identifier(table)
        self._join_spec: _TokenUserJoinSpec | object | None = _UNSET
        self._join_verified = False

    def _query(self) -> Query:
        # A revoked token must stop working at once, so never ask a replica.
        return self._db.table(self._table).use_writer()

    def _migration_hint(self) -> AbstractContextManager[None]:
        return missing_table_hint(
            (self._table,),
            f"The table {self._table} is missing. Add a migration that calls "
            "karu.auth.create_api_tokens_table, and run `migrate`.",
        )

    async def _owned(self, owner: Any) -> Query:
        if owner is _UNSET:
            return self._query()
        if owner is None:
            raise TypeError("owner is None. Leave it out to mean every token.")
        if not isinstance(owner, ApiToken):
            return self._query().where("user_id", await self._stored_id(owner))
        if owner.user_id is None:
            return self._query().where_in("id", [])  # a program has no tokens of its own
        return self._query().where("user_id", owner.user_id)

    async def _find_user(self, user_id: int | str) -> Any | None:
        return None if self._users is None else await self._users.find_by_id(user_id)

    async def _stored_id(self, user: Any) -> int | str:
        """Return the user's id, after checking that it means this same user here."""
        user_id = principal_id(user)
        if type(await self._find_user(user_id)) is not type(user):
            raise ValueError(
                f"This {type(user).__name__} can't have tokens here: Options(users=...) doesn't "
                "find it. Save it first, or pass the provider of its class to ApiTokens."
            )
        return user_id

    async def create(
        self,
        name: str,
        *,
        scopes: Iterable[str],
        user: Any = _UNSET,
        expires_in: timedelta | None = None,
    ) -> NewApiToken:
        """Store a new token and return it with its secret, which is readable only now.

        ``["*"]`` gives every scope. Without ``expires_in`` it works until it is revoked. Without
        ``user`` it belongs to a program rather than a person, and signs in as an ``ApiToken``.
        """
        name = name.strip()
        if not 0 < len(name) <= _MAX_NAME:
            raise ValueError(f"Give the token a name of 1 to {_MAX_NAME} characters.")
        if expires_in is not None and expires_in <= timedelta(0):
            raise ValueError("expires_in must be longer than zero.")
        created_at = now()
        row: dict[str, Any] = {
            "id": ulid(),
            "name": name,
            "scopes": " ".join(checked_scopes(scopes)),
            "expires_at": None if expires_in is None else created_at + expires_in,
            "last_used_at": None,
            "created_at": created_at,
        }
        if user is None:
            raise TypeError("user is None. Leave it out for a token that belongs to no user.")
        if user is not _UNSET:
            row["user_id"] = await self._stored_id(user)
        plain_text = secrets.token_urlsafe(32)
        with self._migration_hint():
            await self._query().insert({**row, "token_hash": _hash(plain_text)})
        return NewApiToken(_from_row(row), plain_text)

    async def find(self, plain_text: str) -> ApiToken | None:
        """Return the token with this secret, unless it expired or was revoked."""
        with self._migration_hint():
            row = await self._query().where("token_hash", _hash(plain_text)).first()
        if row is None:
            return None
        token = _from_row(row)
        return token if token.expires_at is None or now() < token.expires_at else None

    def _resolve_join_spec(self) -> _TokenUserJoinSpec | None:
        if self._join_spec is _UNSET:
            self._join_spec = _build_token_user_join(self._table, self._users, self._db)
        return self._join_spec if isinstance(self._join_spec, _TokenUserJoinSpec) else None

    async def _find_with_user(self, plain_text: str) -> tuple[ApiToken, Any] | None:
        spec = self._resolve_join_spec()
        if spec is None:
            return None
        params = {"token_hash": _hash(plain_text)}

        async def _run(conn: Any) -> Mapping[str, Any] | None:
            result = await conn.execute(spec.stmt, params)
            return result.mappings().first()

        try:
            row = await self._db._execute(
                _run,
                sql_hint=spec.stmt,
                params_hint=params,
                is_write=False,
                force_writer=True,
                retry=True,
                undo_on_error=not self._join_verified,
            )
        except DBError:
            if self._join_verified:
                raise
            # E.g. program-only api_tokens table without user_id, or missing table: disable the
            # join fast path and let the standard path run (with its migration hint).
            self._join_spec = None
            return None

        self._join_verified = True
        if row is None:
            return None
        token_row = {name: row[f"__karu_t_{name}"] for name in _TOKEN_COL_NAMES}
        token = _from_row(token_row)
        if token.expires_at is not None and now() >= token.expires_at:
            return None
        if token.user_id is None:
            return token, token
        if row[spec.pk_alias] is None:
            return None
        return token, _hydrate_user(spec, row)

    async def authenticate(self, request: Request) -> Any | None:
        """Return whom the request's bearer token acts for: its user, or the token itself.

        This is what ``via(app_tokens.authenticate)`` and ``via(api_token)`` sign in with.
        """
        plain_text = request.bearer_token()
        if plain_text is None:
            return None

        spec = self._resolve_join_spec()
        if spec is not None:
            matched = await self._find_with_user(plain_text)
            if self._join_spec is not None:
                if matched is None:
                    return None
                token, principal = matched
                await self._note_use(token)
                if (unit := current_unit()) is not None:
                    unit.set_extra(AUTH_TOKEN_SCOPE_KEY, token)
                return principal

        token = await self.find(plain_text)
        if token is None:
            return None
        principal = token
        if token.user_id is not None:
            principal = await self._find_user(token.user_id)
            if principal is None:
                return None
        await self._note_use(token)
        if (unit := current_unit()) is not None:
            unit.set_extra(AUTH_TOKEN_SCOPE_KEY, token)
        return principal

    async def _note_use(self, token: ApiToken) -> None:
        """Remember when the token was used, with at most one write a minute."""
        moment = now()
        if token.last_used_at is not None and moment - token.last_used_at < _SEEN_EVERY:
            return
        try:
            await self._query().where("id", token.id).update({"last_used_at": moment})
        except DBError:  # such as a locked SQLite file: no reason to refuse the request
            _logger.warning("Could not store when API token %s was used.", token.id, exc_info=True)

    async def all(self, *, owner: Any = _UNSET) -> list[ApiToken]:
        """Return the tokens of ``owner``, or everyone's, the newest first."""
        with self._migration_hint():
            found = (await self._owned(owner)).order_by("created_at", "desc")
            rows = await found.order_by("id", "desc").get()
        return [_from_row(row) for row in rows]

    async def revoke(self, token_id: str, *, owner: Any = _UNSET) -> bool:
        """Delete a token, and return whether there was one. With ``owner``, only one of theirs."""
        if not token_id.isalnum():  # PostgreSQL refuses some characters
            return False
        with self._migration_hint():
            return await (await self._owned(owner)).where("id", token_id).delete() > 0

    async def revoke_all(self, *, owner: Any) -> int:
        """Delete every token of a user, and return how many there were."""
        with self._migration_hint():
            return await (await self._owned(owner)).delete()

    async def prune(self, *, older_than: timedelta = timedelta(0)) -> int:
        """Delete the tokens that expired at least ``older_than`` ago, and return how many."""
        with self._migration_hint():
            return await self._query().where("expires_at", "<=", now() - older_than).delete()
