"""``name[]``, ``name[0]`` and ``name[key]`` as Inertia's client and HTML forms send them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from pydantic import BaseModel

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.testing import TestClient
from karu.validation import UploadedFile
from karu.web import Limits, Request, Response, json_response
from karu.web._nested import nest_pairs


class Item(BaseModel):
    name: str
    qty: int = 1
    files: list[UploadedFile] = []


class Order(BaseModel):
    user: dict[str, str] = {}
    tags: list[str] = []
    items: list[Item] = []
    attachments: list[UploadedFile] = []


def _show(order: Order) -> dict[str, Any]:
    return {
        "user": order.user,
        "tags": order.tags,
        "items": [[i.name, i.qty, [f.filename for f in i.files]] for i in order.items],
        "attachments": [f.filename for f in order.attachments],
    }


async def _store(request: Request) -> Response:
    return json_response(_show(await request.validate(Order)))


async def _search(request: Request) -> Response:
    return json_response(_show(await request.validate_query(Order)))


async def _raw(request: Request) -> Response:
    one = await request.file("doc")
    return json_response(
        {
            "input": await request.input("user.password"),
            "one": one.filename if one else None,
            "all": [f.filename for f in await request.files("doc")],
        }
    )


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[TestClient]:
    def web(router: Any) -> None:
        router.post("/orders", _store)
        router.get("/orders", _search)
        router.post("/raw", _raw)
        router.post("/shallow", _raw).limits(Limits(max_depth=1))

    env = read_testing_env({}, root=tmp_path)
    async with TestClient(App(Options(env=env, routes=Routes(web=web)))) as client:
        yield client


def _file(key: str, name: str) -> tuple[str, tuple[str, bytes, str]]:
    return key, (name, b"hi", "text/plain")


async def _post(client: TestClient, path: str, **kwargs: Any) -> Any:
    with client.without_csrf():
        headers = {"accept": "application/json", **kwargs.pop("headers", {})}
        return await client.post(path, headers=headers, **kwargs)


async def test_arrays_objects_and_files_from_inertia(client: TestClient) -> None:
    data = {
        "user[name]": "Ann",
        "tags[0]": "x",
        "tags[1]": "y",
        "items[0][name]": "a",
        "items[0][qty]": "2",
        "items[1][name]": "b",
    }
    files = [
        _file("items[1][files][0]", "c.txt"),
        _file("attachments[0]", "a.txt"),
        _file("attachments[1]", "b.txt"),
    ]

    response = await _post(client, "/orders", data=data, files=files)

    assert response.json() == {
        "user": {"name": "Ann"},
        "tags": ["x", "y"],
        "items": [["a", 2, []], ["b", 1, ["c.txt"]]],
        "attachments": ["a.txt", "b.txt"],
    }


@pytest.mark.parametrize("key", ["attachments", "attachments[]", "attachments[0]"])
async def test_one_file_is_still_a_list(client: TestClient, key: str) -> None:
    response = await _post(client, "/orders", files=[_file(key, "a.txt")])

    assert response.json()["attachments"] == ["a.txt"]


async def test_query_with_brackets(client: TestClient) -> None:
    query = urlencode([("tags[]", "a"), ("user[name]", "Ann")])

    response = await client.get(f"/orders?{query}")

    assert response.json()["tags"] == ["a"]
    assert response.json()["user"] == {"name": "Ann"}


async def test_an_empty_file_input_does_not_move_the_others(client: TestClient) -> None:
    # As a browser sends an empty file input: with ``filename=""``.
    body = "".join(
        f'--x\r\nContent-Disposition: form-data; name="attachments[{i}]"; filename="{name}"\r\n'
        f"Content-Type: text/plain\r\n\r\n{content}\r\n"
        for i, (name, content) in enumerate([("", ""), ("b.txt", "hi")])
    )

    response = await _post(
        client,
        "/orders",
        content=f"{body}--x--\r\n".encode(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )

    assert response.json()["attachments"] == ["b.txt"]


async def test_transforms_see_dotted_paths(client: TestClient) -> None:
    response = await _post(
        client, "/raw", data={"user[password]": " pw ", "x": "1"}, files=[_file("doc[1]", "b")]
    )

    assert response.json() == {"input": " pw ", "one": "b", "all": ["b"]}


async def test_files_are_found_in_index_order(client: TestClient) -> None:
    files = [_file("doc[1]", "b"), _file("doc[0]", "a")]

    response = await _post(client, "/raw", files=files)

    assert response.json() == {"input": None, "one": "a", "all": ["a", "b"]}


async def test_missing_numbers_are_not_a_list(client: TestClient) -> None:
    response = await _post(client, "/orders", data={"tags[0]": "a", "tags[2]": "c"})

    assert response.status_code == 422
    assert list(response.json()["errors"]) == ["tags"]


@pytest.mark.parametrize(
    "data",
    [
        {"user": "a", "user[name]": "b"},
        {"user[name]": "b", "user[name][first]": "c"},
        {"tags[]": "a", "tags[0]": "b"},
        {"items[][name]": "a"},
        {"a" + "[b]" * 10: "c"},
        {f"a[{n}]": "x" for n in range(1001)},
    ],
)
async def test_keys_that_cannot_be_read_are_refused(
    client: TestClient, data: dict[str, str]
) -> None:
    response = await _post(client, "/orders", data=data)

    assert response.status_code == 400


async def test_limits_apply_to_the_query_and_the_route(client: TestClient) -> None:
    deep = "a" + "[b]" * 10
    too_many = urlencode([(f"a[{n}]", "x") for n in range(1001)])

    assert (await client.get(f"/orders?{urlencode({deep: 'c'})}")).status_code == 400
    assert (await client.get(f"/orders?{too_many}")).status_code == 400
    assert (await _post(client, "/shallow", data={"a[b]": "c"})).status_code == 400


async def test_an_object_is_not_taken_as_one_item_of_a_list(client: TestClient) -> None:
    response = await _post(client, "/orders", data={"items[first][name]": "a"})

    assert response.status_code == 422
    assert list(response.json()["errors"]) == ["items"]


async def test_a_very_long_number_is_an_ordinary_key(client: TestClient) -> None:
    key = f"a[{'1' * 5000}]"

    assert (await _post(client, "/orders", data={key: "x"})).status_code == 200
    response = await _post(client, "/raw", files=[_file(f"doc[{'1' * 100}]", "a")])
    assert response.json()["all"] == []


async def test_files_do_not_count_as_keys_with_brackets(client: TestClient) -> None:
    files = [_file("attachments[]", f"{n}.txt") for n in range(600)]
    data = {f"tags[{n}]": "x" for n in range(600)}

    response = await _post(client, "/orders", data=data, files=files)

    assert response.status_code == 200


async def test_an_empty_row_keeps_its_place(client: TestClient) -> None:
    body = "".join(
        f'--x\r\nContent-Disposition: form-data; name="{key}"; filename="{name}"\r\n'
        f"Content-Type: text/plain\r\n\r\n\r\n"
        for key, name in [("items[0][files][0]", ""), ("items[1][files][0]", "b.txt")]
    )

    response = await _post(
        client,
        "/orders",
        content=f"{body}--x--\r\n".encode(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )

    # The first row is there, and lacks its name like the second.
    assert sorted(response.json()["errors"]) == ["items.0.name", "items.1.name"]


async def test_file_takes_the_last_of_a_repeated_key(client: TestClient) -> None:
    response = await _post(client, "/raw", files=[_file("doc", "old"), _file("doc", "new")])

    assert response.json()["one"] == "new"


async def test_file_skips_an_empty_input_of_the_same_name(client: TestClient) -> None:
    body = "".join(
        f'--x\r\nContent-Disposition: form-data; name="doc"; filename="{name}"\r\n'
        f"Content-Type: text/plain\r\n\r\n{content}\r\n"
        for name, content in [("a.txt", "hi"), ("", "")]
    )

    response = await _post(
        client,
        "/raw",
        content=f"{body}--x--\r\n".encode(),
        headers={"content-type": "multipart/form-data; boundary=x"},
    )

    assert response.json()["one"] == "a.txt"


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        (["d[0][0]", "d[1][0]"], [[], ["f"]]),
        (["d[0][]", "d[1][]"], [[], ["f"]]),
        (["d[0][x]", "d[1][x]"], [{}, {"x": "f"}]),
        (["d[0]", "d[1]"], ["f"]),
        (["d[1][x]", "d[0][x]"], [{}, {"x": "f"}]),
    ],
)
def test_only_rows_before_a_filled_one_are_kept(keys: list[str], expected: list[Any]) -> None:
    # The value of row 0 is left empty, as an untouched file input is.
    values = ["f" if key.startswith("d[1]") else "" for key in keys]
    pairs = list(zip(keys, values, strict=True))

    assert nest_pairs(pairs, skip=lambda value: value == "") == {"d": expected}


def test_an_empty_row_at_the_end_is_dropped() -> None:
    pairs = [("d[0][x]", "f"), ("d[1][x]", "")]

    assert nest_pairs(pairs, skip=lambda value: value == "") == {"d": [{"x": "f"}]}
