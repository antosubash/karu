"""Validation messages name their field one way."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field, field_validator

from karu import App, Options
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.validation import ValidationError, validate


class _Line(BaseModel):
    unit_price: float = Field(gt=0)
    line_code: str
    item_name: str

    @field_validator("line_code")
    @classmethod
    def _known(cls, value: str) -> str:
        if value != "a":
            raise ValueError("That code is not known.")
        return value


async def test_messages_name_their_field_in_one_style() -> None:
    env = read_testing_env({"APP_KEY": generate_key()})
    async with App(Options(env=env)) as app, app.scope():
        with pytest.raises(ValidationError) as caught:
            await validate(_Line, {"unit_price": 0, "line_code": "b"})
    assert caught.value.errors == {
        "unit_price": ["The unit price field: Input should be greater than 0"],
        "line_code": ["That code is not known."],
        "item_name": ["The item name field is required."],
    }


async def test_validate_refuses_its_arguments_the_wrong_way_round() -> None:
    line = _Line(unit_price=1, line_code="a", item_name="x")
    for data, model in (({"name": "x"}, _Line), (line, _Line), ("{}", _Line)):
        with pytest.raises(TypeError, match=r"expects \(model_cls, data\)"):
            await validate(data, model)  # ty: ignore[invalid-argument-type]
