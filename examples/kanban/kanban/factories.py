"""Model factories (Faker-backed via ``karu[testing]``)."""

from __future__ import annotations

from typing import Any

from kanban.models import Board, Card, Column, Comment, User
from karu.factory import Factory

# Not a valid hash: factory users cannot log in; hash a real password where one is needed.
PASSWORD_HASH_PLACEHOLDER = "!"  # noqa: S105


class UserFactory(Factory[User]):
    model = User

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.name(),
            "email": fake.email(),
            "password": PASSWORD_HASH_PLACEHOLDER,
        }


class BoardFactory(Factory[Board]):
    model = Board

    def definition(self, fake: Any) -> dict[str, Any]:
        return {
            "name": fake.sentence(nb_words=3).rstrip("."),
            "slug": fake.slug(),
            "description": fake.sentence(),
        }


class ColumnFactory(Factory[Column]):
    model = Column

    def definition(self, fake: Any) -> dict[str, Any]:
        return {"name": fake.word().title(), "position": 0}


class CardFactory(Factory[Card]):
    model = Card

    def definition(self, fake: Any) -> dict[str, Any]:
        return {"title": fake.sentence(nb_words=4).rstrip("."), "description": fake.paragraph()}


class CommentFactory(Factory[Comment]):
    model = Comment

    def definition(self, fake: Any) -> dict[str, Any]:
        return {"body": fake.sentence()}
