"""Copies of a response, and JSON that skips the checks for plain values."""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.datastructures import MutableHeaders

from karu._internal.json import encode_client_json, encode_json
from karu.cookie import Cookie
from karu.web import Response
from karu.web.send import build_raw_headers


def _full(cls: type[Response] = Response) -> Response:
    return cls(
        status=201,
        headers=MutableHeaders({"x-one": "1"}),
        body=b"body",
        cookies=[Cookie("a", "1")],
        stream_factory=lambda: None,  # ty: ignore[invalid-argument-type]
        file_path=Path("a.txt"),
        filename="b.txt",
        content_disposition_type="inline",
        media_type="text/plain",
    )


@dataclasses.dataclass(slots=True, kw_only=True)
class _Tagged(Response):
    tag: str = ""


@pytest.mark.parametrize("cls", [Response, _Tagged])
def test_a_copy_keeps_every_field(cls: type[Response]) -> None:
    resp = _full(cls)
    if isinstance(resp, _Tagged):
        resp.tag = "kept"
    for field in dataclasses.fields(cls):
        default = field.default
        if default is not dataclasses.MISSING:
            assert getattr(resp, field.name) != default, f"give {field.name} a value above"
    copy = resp.with_header("x-one", "1")
    assert type(copy) is cls
    for field in dataclasses.fields(cls):
        assert getattr(copy, field.name) == getattr(resp, field.name)
    copy.headers["x-one"] = "2"
    copy.cookies.clear()
    assert resp.headers["x-one"] == "1"
    assert len(resp.cookies) == 1


@pytest.mark.parametrize(
    ("before", "add", "after"),
    [
        (None, "Origin", ["Origin"]),
        (None, " Origin ", ["Origin"]),
        (None, " ", []),
        (None, "A, B,a", ["A, B"]),
        ("Accept", "Origin", ["Accept, Origin"]),
        ("origin", "Origin", ["origin"]),
    ],
)
def test_vary_lists_each_name_once(before: str | None, add: str, after: list[str]) -> None:
    resp = Response(headers=MutableHeaders({"vary": before} if before else {}))
    assert resp.with_vary(add).headers.getlist("vary") == after


def test_sending_does_not_replace_or_change_the_headers_of_the_response() -> None:
    headers = MutableHeaders({"Content-Type": "text/csv", "Content-Length": "7"})
    raw = build_raw_headers(headers, [], default_media_type="text/plain", body_len=3)
    assert raw == [(b"content-type", b"text/csv"), (b"content-length", b"7")]
    empty = MutableHeaders()
    assert build_raw_headers(empty, [], default_media_type="text/plain", body_len=3) == [
        (b"content-type", b"text/plain"),
        (b"content-length", b"3"),
    ]
    assert empty.raw == []


def test_response_accepts_plain_mapping_headers_and_exposes_mutable_headers() -> None:
    resp = Response(body=b"a,b\n1,2\n", headers={"Content-Type": "text/csv", "X-Test": "1"})
    assert isinstance(resp.headers, MutableHeaders)
    resp.headers.append("X-Test", "2")
    assert resp.headers["content-type"] == "text/csv"
    assert resp.headers.getlist("x-test") == ["1", "2"]
    assert Response(headers=None).headers.raw == []
    existing = MutableHeaders({"X-A": "1"})
    assert Response(headers=existing).headers is existing


class _Level(enum.IntEnum):
    HIGH = 3


class _Secret(str):
    __slots__ = ()
    __karu_refuse_json__ = True


class _Hidden(str):
    __slots__ = ()
    __karu_hidden__ = True


@pytest.mark.parametrize("encode", [encode_json, encode_client_json])
def test_plain_values_in_a_dict_are_written_like_any_other(encode: Callable[[Any], bytes]) -> None:
    value = {"a": None, "b": True, "c": 1, "d": 1.5, "e": "x", "f": _Level.HIGH, 2: "n", None: 1}
    assert encode(value) == (b'{"a":null,"b":true,"c":1,"d":1.5,"e":"x","f":3,"2":"n","null":1}')
    assert encode({"kept": 1, "gone": _Hidden("x")}) == b'{"kept":1}'
    with pytest.raises(TypeError, match="secret"):
        encode({"a": 1, "b": _Secret("x")})
    with pytest.raises(TypeError, match="secret"):
        encode({"a": 1, _Secret("x"): 1})


def test_a_converter_also_gets_the_plain_values_of_a_dict() -> None:
    assert encode_json({"a": 1}, convert=lambda v: "one" if v == 1 else v) == b'{"a":"one"}'
