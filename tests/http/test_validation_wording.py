"""Messages say what a value must be, in plain words."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, time
from uuid import UUID

import pytest
from pydantic import BaseModel

from karu.validation import ImageRule, ValidationContext, ValidationError, validate


@dataclass
class _Point:
    x: int


class _Kinds(BaseModel):
    quantity: int
    price: float
    active: bool
    due_on: date
    starts_at: datetime
    opens: time
    title: str
    tags: list[str]
    key: UUID
    meta: dict[str, int]
    codes: frozenset[str]
    queue: deque[int]
    point: _Point


async def test_a_value_of_the_wrong_kind_says_what_it_must_be() -> None:
    with pytest.raises(ValidationError) as caught:
        await validate(_Kinds, {**dict.fromkeys(_Kinds.model_fields, "x"), "title": 5})
    assert {path: messages[0] for path, messages in caught.value.errors.items()} == {
        "quantity": "The quantity field must be a whole number.",
        "price": "The price field must be a number.",
        "active": "The active field must be true or false.",
        "due_on": "The due on field must be a date.",
        "starts_at": "The starts at field must be a date and time.",
        "opens": "The opens field must be a time.",
        "title": "The title field must be text.",
        "tags": "The tags field must be a list.",
        "key": "The key field must be a UUID.",
        "meta": "The meta field must be an object.",
        "codes": "The codes field must be a list.",
        "queue": "The queue field must be a list.",
        "point": "The point field must be an object.",
    }


async def test_a_body_that_is_not_an_object() -> None:
    with pytest.raises(ValidationError) as caught:
        await validate(_Kinds, [1])
    assert caught.value.errors == {"__root__": ["The input must be an object."]}


@pytest.mark.parametrize(
    ("limit", "shown"),
    [
        (8_000_000, "8 MB"),
        (2 * 1024 * 1024, "2 MB"),
        (10_000, "10 KB"),
        (1_024_000, "1.02 MB"),
        (16_000_000, "16 MB"),
        (2_000_000_000, "2 GB"),
    ],
)
async def test_a_size_limit_is_written_as_it_was_given(limit: int, shown: str) -> None:
    rule = ImageRule(max_bytes=limit, mimes=())
    found = await rule.check(b"x" * (limit + 1), ValidationContext(field_path="photo"))
    assert found == [f"The photo must not exceed {shown}."]
