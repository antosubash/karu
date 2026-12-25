"""What ``make:model User`` adds: the model that a login needs, as ``karu new --auth`` writes it."""

from __future__ import annotations

from collections.abc import Sequence

from karu.scaffold._fields import Field

__all__ = ["USER_FACTORY_STATES", "USER_HINT", "USER_METHODS", "user_fields"]

_FIELDS = (
    Field("name", "string", length=120),
    Field("email", "string", unique=True),
    Field("password", "string"),
    Field("remember_token_hash", "string", nullable=True, length=64, hidden=True),
    Field("email_verified_at", "datetime", nullable=True),
)

USER_METHODS = '''
    @validates("email")
    def _lower_email(self, _name: str, email: str) -> str:
        """A login looks for the address in lower case."""
        return email.lower()

    def auth_email(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        return self.email_verified_at is not None

    def mark_email_as_verified(self) -> None:
        self.email_verified_at = now()

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token
'''

# What USER_METHODS defines or calls in the class body. A field of that name would replace it.
_TAKEN = frozenset(
    {"validates", "auth_email", "has_verified_email", "mark_email_as_verified"}
    | {"auth_id", "auth_password", "remember_token", "set_remember_token"}
)

USER_FACTORY_STATES = '''
    def unverified(self) -> Self:
        """A user who hasn't opened the link in the mail yet."""
        return self.state(email_verified_at=None)
'''

USER_HINT = (
    "Let users sign in with Options(users=ModelUsers(User, "
    'remember_token_col="remember_token_hash")) in app/bootstrap.py, with # noqa: S106.'
)


def user_fields(extra: Sequence[Field]) -> list[Field]:
    """The login's columns and then ``extra``. Raises ``ValueError`` when the two disagree.

    A field of ``extra`` that the login has anyway is left out, as long as it says the same.
    """
    own = {field.name: field for field in _FIELDS}
    fields = list(_FIELDS)
    for field in extra:
        for used in (field.name, field.relation):
            if used in _TAKEN or (used == field.relation and used in own):
                raise ValueError(f"A User can't have a field {used!r}: the login uses that name.")
        fixed = own.get(field.name)
        if fixed is None:
            fields.append(field)
        elif (field.type, field.nullable) != (fixed.type, fixed.nullable):
            kind = f"{fixed.type}?" if fixed.nullable else fixed.type
            raise ValueError(f"A User has {field.name}:{kind} already, for the login.")
    return fields
