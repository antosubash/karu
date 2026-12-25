"""Users for tests and seeders."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.models import User
from karu.factory import Factory

if TYPE_CHECKING:
    from faker import Faker


class UserFactory(Factory[User]):
    """``await UserFactory().create()`` saves one user."""

    model = User

    def definition(self, fake: Faker) -> dict[str, Any]:
        return {"name": fake.name(), "email": f"{fake.uuid4()}@example.com", "password": ""}
