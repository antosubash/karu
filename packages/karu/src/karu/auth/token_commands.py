"""Console commands that create, list, revoke and prune API tokens."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import click

from karu.auth.tokens import ApiTokens
from karu.console._click import Duration, ValueOption
from karu.console.command import ConsoleContext

__all__ = ["TokenCreateCommand", "TokenListCommand", "TokenPruneCommand", "TokenRevokeCommand"]


def _tokens(c: ConsoleContext) -> ApiTokens:
    c.require_app()
    return c.app.api_tokens


def _minute(moment: datetime | None, otherwise: str) -> str:
    return otherwise if moment is None else f"{moment:%Y-%m-%d %H:%M}"


class TokenCreateCommand:
    """Create an API token and print it once."""

    name = "token:create"
    description = "Create an API token and print it."
    params = (
        click.Argument(["name"]),
        ValueOption(
            ["--scope", "scopes"],
            multiple=True,
            required=True,
            help="What the token may do. Repeat it for more, or use '*' for everything.",
        ),
        ValueOption(["--user"], metavar="ID", help="The user that the token acts for."),
        ValueOption(
            ["--days"],
            type=Duration("days"),
            help="How long it works. By default until it is revoked.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        tokens = _tokens(c)
        owner: dict[str, Any] = {}
        if (user_id := c.params["user"]) is not None:
            users: Any = c.app.users
            user = None if users is None else await users.find_by_id(user_id)
            if user is None:
                c.error(f"There is no user {user_id}.")
                return 1
            owner["user"] = user
        try:
            created = await tokens.create(
                c.params["name"],
                scopes=c.params["scopes"],
                expires_in=c.params["days"],
                **owner,
            )
        except ValueError as exc:
            c.error(str(exc))
            return 1
        c.info(f"Created token {created.token.id}. Copy it now, it can't be shown again:")
        c.echo_raw(created.plain_text)
        return 0


class TokenListCommand:
    """List API tokens, without their secrets."""

    name = "token:list"
    description = "List the API tokens."
    params = ()

    async def handle(self, c: ConsoleContext) -> int:
        found = await _tokens(c).all()
        if not found:
            c.info("No API tokens.")
            return 0
        c.table(
            ("ID", "Name", "User", "Scopes", "Last used", "Expires"),
            [
                (
                    str(token.id),
                    token.name,
                    "" if token.user_id is None else str(token.user_id),
                    " ".join(token.scopes),
                    _minute(token.last_used_at, "never"),
                    _minute(token.expires_at, "never"),
                )
                for token in found
            ],
            title="API tokens",
            no_wrap_columns=("ID",),
        )
        return 0


class TokenRevokeCommand:
    """Revoke one API token."""

    name = "token:revoke"
    description = "Revoke an API token."
    params = (click.Argument(["id"]),)

    async def handle(self, c: ConsoleContext) -> int:
        token_id = c.params["id"]
        if not await _tokens(c).revoke(token_id):
            c.error(f"There is no token {token_id}.")
            return 1
        c.info(f"Revoked token {token_id}.")
        return 0


class TokenPruneCommand:
    """Delete expired API tokens."""

    name = "token:prune"
    description = "Delete the API tokens that expired a number of days ago."
    params = (
        ValueOption(
            ["--days", "older_than"],
            type=Duration("days"),
            required=True,
            help="Delete tokens that expired at least this long ago.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        count = await _tokens(c).prune(older_than=c.params["older_than"])
        c.info(f"Deleted {count} token(s).")
        return 0
