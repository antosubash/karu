"""Users for tests and seeders."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Self

from karu.dates import now
from karu.factory import Factory

from app.models import User

if TYPE_CHECKING:
    from faker import Faker


class UserFactory(Factory[User]):
    """``await UserFactory().create()`` saves one user, whose address is verified.

    The empty password fits no login. To log in through the form, pass a hashed one:
    ``password=await app.hasher.make("secret")``.
    """

    model = User

    def definition(self, fake: Faker) -> dict[str, Any]:
        return {
            "name": fake.name(),
            "email": f"{fake.uuid4()}@example.com",
            "password": "",
            "email_verified_at": now(),
        }

    def unverified(self) -> Self:
        """A user who hasn't opened the link in the mail yet."""
        return self.state(email_verified_at=None)
