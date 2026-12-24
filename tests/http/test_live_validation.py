"""Live validation (Precognition): what it answers, and what it must not skip."""

from __future__ import annotations

from typing import Any, cast

import pytest
from pydantic import BaseModel, Field

from karu import Options, Routes
from karu.testing import TestClient
from karu.validation import ValidationError, _typed, field, validate
from karu.validation._typed import parse_as
from karu.validation.precognition import PrecognitionShortCircuit
from karu.web import Request, Response, json_response


class _Filters(BaseModel):
    org: int
    q: str = ""


async def test_a_call_that_is_not_the_last_checks_every_rule() -> None:
    org_exists = field("org", lambda _value: "Unknown.")
    with pytest.raises(PrecognitionShortCircuit):
        await validate(
            _Filters, {"org": 9}, org_exists, validate_only=["q"], precognitive=True, final=False
        )


async def test_validating_inside_authorize_does_not_end_the_request() -> None:
    class _Guarded(BaseModel):
        name: str

        @classmethod
        async def authorize(cls, _request: Request) -> bool:
            return (await validate(_Filters, {"org": 1})).org == 1

    async def handler(request: Request) -> Response:
        return json_response((await request.validate(_Guarded)).name)

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        res = await client.post_json("/api/x", {}, headers={"Precognition": "true"})
        assert list(res.json()["errors"]) == ["name"]


async def test_a_missing_parent_is_reported_whichever_name_the_client_asks_by() -> None:
    class _Address(BaseModel):
        city: str

    class _Person(BaseModel):
        address: _Address = Field(alias="addr")

    for asked, reported in (("address.city", "address"), ("addr.city", "addr")):
        with pytest.raises(ValidationError) as caught:
            await validate(_Person, {}, validate_only=[asked], precognitive=True)
        assert list(caught.value.errors) == [reported]


async def test_errors_inside_a_union_parse_it_once() -> None:
    parsed = 0

    class _Row(BaseModel):
        x: int

    class _Rows(BaseModel):
        rows: list[_Row] | dict[str, _Row]

    def _count(*args: Any, **kwargs: Any) -> Any:
        nonlocal parsed
        parsed += 1
        return parse_as(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch, pytest.raises(ValidationError):
        patch.setattr(_typed, "parse_as", _count)
        rows = [{"x": "bad"}] * 50
        await validate(_Rows, {"rows": rows}, validate_only=["rows.0.x"], precognitive=True)
    assert parsed <= 3
