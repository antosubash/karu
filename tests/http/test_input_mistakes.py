"""What a client gets wrong is answered with what is wrong, not with a 500 or silence."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, Routes
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.session import MemorySessionStore, StartSession
from karu.testing import TestClient
from karu.validation import Exists, UploadedFile, ValidationContext, field
from karu.web import Request, Response, json_response

HTML = "text/html"


class _Base(DeclarativeBase):
    pass


class _User(_Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)


class Profile(BaseModel):
    name: str
    age: int | None = None
    avatar: UploadedFile | None = None

    @staticmethod
    def labels() -> dict[str, str]:
        return {"name": "full name"}


class Doc(BaseModel):
    file: UploadedFile


class Filter(BaseModel):
    status: int = 0


async def _store(request: Request) -> Response:
    return json_response((await request.validate(Profile)).name)


async def _upload(request: Request) -> Response:
    await request.validate(Doc)
    return json_response("ok")


async def _search(request: Request) -> Response:
    await request.validate_query(Filter)
    return json_response(request.query_int("page", 1))


async def _show(request: Request) -> Response:
    return json_response(request.path_int("id"))


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[TestClient]:
    def web(router: Any) -> None:
        router.post("/profiles", _store)
        router.post("/docs", _upload)
        router.get("/search", _search)
        router.get("/things/{id}", _show)

    def middleware(stacks: Any) -> None:
        stacks.web.append(StartSession(MemorySessionStore()))

    env = read_testing_env({"APP_KEY": generate_key()}, root=tmp_path)
    options = Options(env=env, routes=Routes(web=web), middleware=middleware)
    async with TestClient(App(options)) as client:
        yield client


async def _errors(client: TestClient, path: str, **kwargs: Any) -> Any:
    headers = {"accept": "application/json", **kwargs.pop("headers", {})}
    with client.without_csrf():
        return await client.post(path, headers=headers, **kwargs)


@pytest.mark.parametrize("body", [{}, {"name": None}, {"name": ""}])
async def test_an_empty_required_field_says_so(client: TestClient, body: dict[str, Any]) -> None:
    response = await _errors(client, "/profiles", json=body)

    assert response.json()["errors"] == {"name": ["The full name field is required."]}


@pytest.mark.parametrize("data", [{}, {"file": ""}])
async def test_an_empty_upload_says_it_is_required(
    client: TestClient, data: dict[str, str]
) -> None:
    response = await _errors(client, "/docs", data=data)

    assert response.json()["errors"] == {"file": ["The file field is required."]}


async def test_a_body_that_would_be_ignored_is_refused(client: TestClient) -> None:
    text = await _errors(client, "/profiles", content=b"x", headers={"content-type": "text/plain"})
    bare = await _errors(client, "/profiles", content=b"x")

    assert (text.status_code, bare.status_code) == (415, 415)


async def test_broken_json_is_a_bad_request(client: TestClient) -> None:
    headers = {"content-type": "application/json"}

    response = await _errors(client, "/profiles", content=b"{bad", headers=headers)

    assert response.status_code == 400
    assert response.json() == {"message": "Invalid JSON request body."}


@pytest.mark.parametrize("page", ["abc", "1.5", "1" * 30, "1_000"])
async def test_query_int_refuses_what_is_no_number(client: TestClient, page: str) -> None:
    assert (await client.get(f"/search?page={page}")).status_code == 400


async def test_query_int_default(client: TestClient) -> None:
    assert (await client.get("/search")).json() == 1
    assert (await client.get("/search?page=")).json() == 1
    assert (await client.get("/search?page=3")).json() == 3


async def test_a_number_no_column_holds_is_not_found(client: TestClient) -> None:
    assert (await client.get(f"/things/{2**63}")).status_code == 404
    assert (await client.get(f"/things/{2**63 - 1}")).status_code == 200


async def test_a_typed_address_with_a_bad_query_shows_an_error(client: TestClient) -> None:
    async def get(**headers: str) -> int:
        response = await client.get("/search?status=bogus", headers={"accept": HTML, **headers})
        return response.status_code

    typed = await get()
    same = await get(referer="http://localhost/search?status=bogus")
    from_form = await get(referer="http://localhost/search")
    inertia = await get(**{"x-inertia": "true"})

    assert (typed, same, from_form, inertia) == (422, 422, 303, 303)


async def test_exists_on_a_field_that_is_no_column_says_what_to_pass() -> None:
    context = ValidationContext(model=Profile, field_path="assignee_id")

    with pytest.raises(TypeError, match="pass column="):
        await Exists(_User).check(1, context)
    assert field("assignee_id", Exists(_User, column="id"))


async def test_a_form_without_a_referer_returns_to_its_own_page(client: TestClient) -> None:
    await client.get("/search", headers={"accept": HTML})

    response = await client.get("/search?status=bogus", headers={"accept": HTML})

    assert response.status_code == 303


@pytest.mark.parametrize("site", ["none", "cross-site"])
async def test_a_typed_or_linked_address_is_no_form(client: TestClient, site: str) -> None:
    await client.get("/search", headers={"accept": HTML})
    headers = {"accept": HTML, "sec-fetch-site": site}

    response = await client.get("/search?status=bogus", headers=headers)

    assert response.status_code == 422
