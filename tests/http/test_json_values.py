"""A JSON body has a limit on its values, and the input transforms skip what they keep."""

from __future__ import annotations

import contextlib
import json
from typing import Any

import pytest
from pydantic import BaseModel

from karu import Options, Routes
from karu.middleware.input import EmptyToNone, TrimStrings
from karu.routing import Router
from karu.testing import TestClient
from karu.web import Limits, PayloadTooLargeError, Request, Response, json_response
from karu.web._json_size import check_json_values
from karu.web.input import apply_transforms


class Bulk(BaseModel):
    items: list[Any]


async def _json(request: Request) -> Response:
    await request.json()
    return json_response({})


async def _all_input(request: Request) -> Response:
    await request.all_input()
    return json_response({})


async def _validate(request: Request) -> Response:
    await request.validate(Bulk)
    return json_response({})


def _api(router: Router) -> None:
    router.post("/json", _json)
    router.post("/all", _all_input)
    router.post("/validate", _validate)
    router.post("/bulk", _validate).limits(Limits(max_values=50))


@pytest.mark.parametrize("path", ["/api/json", "/api/all", "/api/validate"])
async def test_a_body_with_too_many_values_is_refused(path: str) -> None:
    async with TestClient(Options(routes=Routes(api=_api))) as client:
        # Both a body that goes to Pydantic as bytes and one that the transforms have to read.
        for item in ("a", " a"):
            fits = {"items": [item] * 199_998}
            (await client.post(path, json=fits)).assert_status(200)
            (await client.post(path, json={"items": [item] * 199_999})).assert_status(413)


async def test_a_route_sets_its_own_number_of_values() -> None:
    async with TestClient(Options(routes=Routes(api=_api))) as client:
        (await client.post("/api/bulk", json={"items": list(range(48))})).assert_status(200)
        (await client.post("/api/bulk", json={"items": list(range(49))})).assert_status(413)


@pytest.mark.parametrize(
    "value", [[1] * 9, {"a": {"b": "c"}, "d": [2.5, True, None]}, ['"', "\\", 'x,[{"']]
)
def test_text_does_not_count(value: Any) -> None:
    def count(node: Any) -> int:
        children = node.values() if isinstance(node, dict) else node
        return 1 + (sum(map(count, children)) if isinstance(node, (dict, list)) else 0)

    for document in (value, [value, ",,,,[[[[{{{{" * 5]):
        raw = json.dumps(document).encode()
        check_json_values(raw, count(document))
        with pytest.raises(PayloadTooLargeError, match="more than"):
            check_json_values(raw, count(document) - 1)


@pytest.mark.parametrize("piece", [b'\\"', b'"\\\n', b',"'])
def test_the_count_of_a_broken_body_ends(piece: bytes) -> None:
    # Takes time with the square of the length if a search starts again at every quote.
    with contextlib.suppress(PayloadTooLargeError):
        check_json_values(b'"' + piece * 200_000 + b"\\" + b"," * 10, 5)


def test_the_built_in_transforms_change_the_same_values_as_before() -> None:
    blank = EmptyToNone(())
    transforms = [TrimStrings()._transform, blank.transform]
    body = {
        "name": "  Ada ",
        "tags": ["a", "", " ", "\u00a0b\u3000", 1, 1.5, True, None],
        "password": " kept ",
        "nested": [{"note": ""}],
    }
    assert apply_transforms(body, transforms) == {
        "name": "Ada",
        "tags": ["a", None, None, "b", 1, 1.5, True, None],
        "password": " kept ",
        "nested": [{"note": None}],
    }
    assert blank.paths == {"tags.1", "tags.2", "nested.0.note"}


def test_other_transforms_still_see_every_value() -> None:
    seen: list[str] = []

    def record(path: str, value: Any) -> Any:
        seen.append(path)
        return value

    apply_transforms({"a": [1, "b"]}, [TrimStrings()._transform, record])
    assert seen == ["a.0", "a.1"]
