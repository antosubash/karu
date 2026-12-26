"""Regression tests for rule lookups, old-input scrubbing, input decoding and Precognition."""

from __future__ import annotations

import io
import time
import zipfile
from datetime import date
from typing import Annotated, Any, ClassVar, Literal, cast
from uuid import UUID

import pydantic
import pytest
from pydantic import AliasPath, BaseModel, ConfigDict, Field, StringConstraints, field_validator

from karu import Options, Routes
from karu.testing import TestClient
from karu.validation import (
    Confirmed,
    Contains,
    CurrentPassword,
    Distinct,
    FieldRule,
    In,
    NotIn,
    RequiredIf,
    RequiredWithout,
    ValidationError,
    field,
    sniff_mime,
    validate,
    validate_request,
)
from karu.validation.precognition import FieldSelection
from karu.web import Request, Response, json_response

type SecretPin = pydantic.SecretStr


async def _errors(cls: Any, data: Any, *rules: FieldRule) -> dict[str, list[str]]:
    with pytest.raises(ValidationError) as caught:
        await validate(cls, data, *rules)
    return {path: list(messages) for path, messages in caught.value.errors.items()}


async def _old_input(cls: Any, data: Any, *rules: FieldRule) -> dict[str, Any]:
    with pytest.raises(ValidationError) as caught:
        await validate(cls, data, *rules)
    return caught.value.old_input


class _Address(BaseModel):
    city: str


class _WithAddress(BaseModel):
    address: _Address


class _Plan(BaseModel):
    plan: str = Field(alias="planName")
    n: int = 0


class _PlanByName(_Plan):
    model_config = ConfigDict(populate_by_name=True)


class _Item(BaseModel):
    type: str = ""
    code: str | None = None


class _Items(BaseModel):
    items: list[_Item]


# --- Which value a rule sees ---------------------------------------------------------------


async def test_decoy_keys_do_not_hide_the_value_the_model_reads() -> None:
    dotted = {"address": {"city": "evil"}, "address.city": "ok"}
    assert "address.city" in await _errors(
        _WithAddress, dotted, field("address.city", NotIn(["evil"]))
    )
    rule = field("plan", NotIn(["evil"]))
    assert "planName" in await _errors(_Plan, {"planName": "evil", "plan": "ok"}, rule)
    # Either accepted key is checked, whichever name the rule uses.
    for name in ("plan", "planName"):
        rule = field(name, NotIn(["evil"]))
        assert "plan" in await _errors(_PlanByName, {"plan": "evil"}, rule)
        assert "planName" in await _errors(_PlanByName, {"planName": "evil"}, rule)


async def test_aliased_field_is_not_reported_when_only_another_field_fails() -> None:
    errors = await _errors(_Plan, {"planName": "a", "n": "x"}, field("plan", In(["a"])))
    assert list(errors) == ["n"]


async def test_alias_that_contains_dots_and_nested_alias_paths() -> None:
    class _Odd(BaseModel):
        dotted: str = Field(alias="user.name")
        deep: str = Field(validation_alias=AliasPath("meta", "tags", 0))

    data = {"user.name": "evil", "meta": {"tags": ["evil"]}}
    rules = [field(name, NotIn(["evil"])) for name in ("user.name", "deep")]
    assert set(await _errors(_Odd, data, *rules)) == {"user.name", "meta.tags.0"}


async def test_in_and_not_in_compare_typed_form_values() -> None:
    class _Level(BaseModel):
        level: int

    assert (await validate(_Level, {"level": "2"}, field("level", In([1, 2])))).level == 2
    assert await _errors(_Level, {"level": "0"}, field("level", NotIn([0])))


async def test_required_if_understands_checkbox_values() -> None:
    class _Form(BaseModel):
        flag: bool = False
        note: str | None = None

    rule = field("note", RequiredIf("flag"))
    assert "note" in await _errors(_Form, {"flag": "on"}, rule)
    await validate(_Form, {"flag": "off"}, rule)
    await validate(_Form, {}, rule)


async def test_wildcard_rules_see_missing_keys_and_siblings() -> None:
    items = [{"type": "x"}, {"type": "y"}, {"type": "x", "code": "1"}]
    errors = await _errors(
        _Items, {"items": items}, field("items.*.code", RequiredIf("items.*.type", "x"))
    )
    assert list(errors) == ["items.0.code"]
    rule = field("items.*.code", RequiredWithout("items.*.type"))
    errors = await _errors(
        _Items,
        {"items": [{}, {"type": "x"}]},
        rule,
    )
    assert list(errors) == ["items.0.code"]


async def test_omitted_optional_fields_skip_value_rules_but_not_current_password() -> None:
    class _Patch(BaseModel):
        plan: str | None = None
        password: str | None = None

    rules = (field("plan", In(["a"]), Contains("a")), field("password", Confirmed()))
    assert (await validate(_Patch, {}, *rules)).plan is None
    assert "password" in await _errors(_Patch, {"password": "x"}, *rules)
    assert "password" in await _errors(_Patch, {"password_confirmation": "x"}, *rules)
    with pytest.raises(ValidationError):
        await validate(_Patch, {}, field("password", CurrentPassword()))


async def test_parsed_applies_annotated_constraints_and_final_applies_validators() -> None:
    seen: list[Any] = []

    class _Form(BaseModel):
        email: Annotated[str, StringConstraints(to_lower=True, strip_whitespace=True)]
        name: str

        @field_validator("name")
        @classmethod
        def _upper(cls, value: str) -> str:
            return value.upper()

    await validate(
        _Form,
        {"email": " FOO ", "name": "bo"},
        field("email", lambda value, ctx: seen.append(ctx.parsed(value))),
        field("name", lambda value, ctx: seen.append((value, ctx.final(value)))),
    )
    assert seen == ["foo", ("bo", "BO")]


@pytest.mark.parametrize("bad", [{"a": ()}, "nope", [1], None])
async def test_rules_hook_refuses_what_it_would_ignore(bad: Any) -> None:
    class _Model(BaseModel):
        a: int

        @classmethod
        def rules(cls) -> Any:
            return bad

    with pytest.raises(TypeError, match="rules"):
        await validate(_Model, {"a": 1})


async def test_rules_hook_may_be_a_generator() -> None:
    class _Model(BaseModel):
        a: int

        @classmethod
        def rules(cls) -> Any:
            yield field("a", lambda _value: "always fails")

    assert await _errors(_Model, {"a": 1}) == {"a": ["always fails"]}


async def test_distinct_is_fast_and_compares_nested_values() -> None:
    class _Many(BaseModel):
        ids: list[Any]

    rule = field("ids", Distinct())
    started = time.perf_counter()
    await validate(_Many, {"ids": list(range(100_000))}, rule)
    assert time.perf_counter() - started < 5
    await validate(_Many, {"ids": [{"a": [1]}, {"a": [2]}]}, rule)
    assert await _errors(_Many, {"ids": [{"a": [1], "b": 2}, {"b": 2, "a": [1]}]}, rule)


# --- Error paths ---------------------------------------------------------------------------


async def test_union_errors_use_the_field_name() -> None:
    class _Cat(BaseModel):
        kind: Literal["cat"]
        lives: int

    class _Dog(BaseModel):
        kind: Literal["dog"]
        age: int

    class _Form(BaseModel):
        v: int | UUID
        pet: Annotated[_Cat | _Dog, Field(discriminator="kind")]
        any_pet: list[_Cat | _Dog] = []

    ran: list[Any] = []
    errors = await _errors(
        _Form,
        {"v": "zz", "pet": {"kind": "cat", "lives": "x"}, "any_pet": [{"kind": "dog", "age": "x"}]},
        field("v", ran.append),
    )
    assert ran == []
    assert len(errors["v"]) == 2
    assert "pet.lives" in errors
    assert {"any_pet.0.age", "any_pet.0.lives"} <= set(errors)
    assert not any("_Cat" in path or "cat" in path.split(".") for path in errors)


# --- Old input -----------------------------------------------------------------------------


class _Secrets(BaseModel):
    dont_flash: ClassVar[Any] = "nickname"

    pin: pydantic.SecretStr
    aliased: SecretPin
    listed: pydantic.SecretStr = Field(validation_alias=AliasPath("creds", 0))
    nickname: str
    n: int


async def test_no_secret_reaches_the_old_input() -> None:
    old = await _old_input(
        _Secrets,
        {
            "pin": "1",
            "pin_confirmation": "1",
            "aliased": "2",
            "creds": ["3"],
            "nickname": "4",
            "new_password": "5",
            "new_password_confirmation": "5",
            "n": "x",
        },
        field("pin", Confirmed()),
    )
    assert old == {"n": "x"}


async def test_json_bytes_keep_old_input_without_rules() -> None:
    class _Form(BaseModel):
        name: str
        n: int

    assert await _old_input(_Form, b'{"name":"bob","n":"x"}') == {"name": "bob", "n": "x"}


# --- Requests ------------------------------------------------------------------------------


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True)

    id: UUID
    day: date


class _Tags(BaseModel):
    tags: list[str]
    note: str | None = None


class _Trimmed(BaseModel):
    a: Annotated[str, StringConstraints(min_length=1)]


class _Query(BaseModel):
    q: str


def _client(saved: list[str]) -> TestClient:
    async def strict(request: Request) -> Response:
        return json_response((await request.validate(_Strict)).day)

    async def array(request: Request) -> Response:
        return json_response([item.a for item in await request.validate(list[_Trimmed])])

    async def tags(request: Request) -> Response:
        return json_response((await request.validate(_Tags)).tags)

    async def query_tags(request: Request) -> Response:
        return json_response((await request.validate_query(_Tags)).tags)

    async def both(request: Request) -> Response:
        await request.validate_query(_Query, final=False)
        await request.validate(_Trimmed)
        saved.append("both")
        return json_response("saved")

    async def plain(request: Request) -> Response:
        await validate(_Trimmed, await request.all_input())
        saved.append("plain")
        return json_response("saved")

    async def nested(request: Request) -> Response:
        await request.validate(_WithAddress)
        return json_response("saved")

    def _api(router: Any) -> None:
        router.post("/strict", strict)
        router.post("/array", array)
        router.post("/tags", tags)
        router.get("/tags", query_tags)
        for path, handler in (("/both", both), ("/plain", plain), ("/nested", nested)):
            router.post(path, handler).precognitive()

    from karu.middleware import ConvertEmptyStrings, TrimStrings
    from karu.validation import HandlePrecognition

    def _middleware(stacks: Any) -> None:
        stacks.api.append(TrimStrings(), ConvertEmptyStrings(), HandlePrecognition())

    return TestClient(Options(routes=Routes(api=_api), middleware=_middleware))


async def _post_raw(client: TestClient, path: str, body: str, **headers: str) -> Any:
    return await client.request(
        "POST",
        path,
        content=body.encode(),
        headers={"content-type": "application/json", "accept": "application/json", **headers},
    )


async def test_json_bodies_do_not_depend_on_whitespace_or_query_strings() -> None:
    async with _client([]) as client:
        compact = '{"id":"12345678-1234-5678-1234-567812345678","day":"2026-01-02"}'
        for path, body in (
            ("/api/strict", compact),
            ("/api/strict", compact.replace(":", ": ")),
            ("/api/strict?x=1", compact),
        ):
            assert (await _post_raw(client, path, body)).json() == "2026-01-02"
        for body in ('[{"a":"x"}]', '[{"a": "x"}]'):
            assert (await _post_raw(client, "/api/array", body)).json() == ["x"]
        (await _post_raw(client, "/api/tags?note=1", "[1]")).assert_status(422)


@pytest.mark.parametrize("blank", ["\\u0020", "\\f", "\u00a0", "\u3000", " "])
async def test_every_kind_of_outer_whitespace_is_trimmed(blank: str) -> None:
    async with _client([]) as client:
        res = await _post_raw(client, "/api/array", f'[{{"a":"{blank}"}}]')
        res.assert_status(422)
        res = await _post_raw(client, "/api/array", f'[{{"a":"{blank}x{blank}"}}]')
        assert res.json() == ["x"]


async def test_one_value_is_enough_for_a_list_field_in_forms_and_queries() -> None:
    async with _client([]) as client:
        assert (await client.get("/api/tags?tags=a")).json() == ["a"]
        assert (await client.get("/api/tags?tags=a&tags=b")).json() == ["a", "b"]
        res = await client.request("POST", "/api/tags", data={"tags": "a"})
        assert res.json() == ["a"]
        # JSON can say what it means, so a plain value there is still an error.
        (await _post_raw(client, "/api/tags", '{"tags": "a"}')).assert_status(422)


async def test_precognition_never_runs_the_action_or_skips_a_later_validation() -> None:
    saved: list[str] = []
    precog = {"precognition": "true"}
    async with _client(saved) as client:
        assert (await _post_raw(client, "/api/both?q=1", "{}", **precog)).status_code == 422
        ok = await _post_raw(client, "/api/both?q=1", '{"a":"x"}', **precog)
        assert ok.status_code == 204
        plain = await _post_raw(client, "/api/plain", '{"a":"x"}', **precog)
        assert plain.status_code == 204
        assert plain.headers["precognition-success"] == "true"
        assert saved == []
        (await _post_raw(client, "/api/both?q=1", '{"a":"x"}')).assert_ok()
        (await _post_raw(client, "/api/plain", '{"a":"x"}')).assert_ok()
        assert saved == ["both", "plain"]


async def test_precognition_reports_a_missing_parent_of_the_requested_field() -> None:
    only = {"precognition": "true", "precognition-validate-only": "address.city"}
    async with _client([]) as client:
        res = await _post_raw(client, "/api/nested", "{}", **only)
        assert res.status_code == 422
        assert list(res.json()["errors"]) == ["address"]
        done = await _post_raw(client, "/api/nested", '{"address":{"city":"x"}}', **only)
        assert done.status_code == 204


def test_precognition_patterns_match_whole_segments_without_backtracking() -> None:
    assert FieldSelection(["items.*.code"]).includes("items.0.code")
    assert FieldSelection(["items"]).includes("items.0.code")
    assert not FieldSelection(["items.*.code"]).includes("items")
    assert not FieldSelection(["items.*.code"]).includes("items.0.name")
    assert FieldSelection(["items.*.code"]).has_inside("items.3")
    assert not FieldSelection(["items.*.code"]).has_inside("other")
    # This process's own time, so that a busy machine doesn't fail it.
    started = time.process_time()
    many = FieldSelection([f"items.*.f{idx}" for idx in range(8000)])
    assert not any(many.includes(f"items.{idx}.name") for idx in range(1000))
    assert time.process_time() - started < 2


async def test_validate_request_function_accepts_final() -> None:
    async def handler(request: Request) -> Response:
        return json_response((await validate_request(request, _Trimmed, final=False)).a)

    routes = Routes(api=lambda router: cast(None, router.post("/x", handler)))
    async with TestClient(Options(routes=routes)) as client:
        assert (await client.post_json("/api/x", {"a": "1"})).json() == "1"


# --- Files ---------------------------------------------------------------------------------


def test_openpyxl_layout_is_recognised_as_excel() -> None:
    names = ["docProps/app.xml", "xl/worksheets/sheet1.xml", "[Content_Types].xml"]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names:
            archive.writestr(name, "x" * (70_000 if "sheet1" in name else 10))
    xlsx = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    assert sniff_mime(buffer.getvalue()[:65536]) == xlsx

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/notes.txt", "[Content_Types].xml")
    assert sniff_mime(buffer.getvalue()) == "application/zip"


async def test_email_rule_validates_addresses_without_extra_dependencies() -> None:
    from pydantic import field_validator

    from karu.validation import Email

    class _EmailForm(BaseModel):
        email: str | None = None

    class _TrimmedEmailForm(BaseModel):
        email: Annotated[str, StringConstraints(to_lower=True, strip_whitespace=True)] | None = None

        @field_validator("email", mode="before")
        @classmethod
        def _blank_to_none(cls, value: Any) -> Any:
            return None if value == "" else value

    await validate(_EmailForm, {"email": "ada@example.com"}, field("email", Email()))
    await validate(_EmailForm, {"email": "ada+tag@sub.example.co.uk"}, field("email", Email()))
    await validate(_EmailForm, {"email": "ada@münchen.de"}, field("email", Email()))
    await validate(_EmailForm, {"email": None}, field("email", Email()))
    await validate(_TrimmedEmailForm, {"email": " ADA@example.com "}, field("email", Email()))
    await validate(_TrimmedEmailForm, {"email": ""}, field("email", Email()))

    for bad in (
        "",
        "not-an-email",
        "ada@localhost",
        "ada@.example.com",
        "ada@example.",
        "ada@foo..bar.com",
        "ada@example.c",
        "ada@127.0.0.10",
        "ada@[not.an.ip]",
        "ada@evil.com/path?a=b#frag",
        "ada@bad/domain.com",
        "ada@a!b.com",
        "ada@exa_mple.com",
        "ada@-example.com",
        "ada@example-.com",
        f"ada@a.{'b' * 64}.com",
        " ada@example.com",
        "ada@example.com\nBcc: evil@example.com",
        "ü\x07@example.com",
        "ü@foo\x01bar.com",
        "ü@foo\x7fbar.com",
        "Ada <ada@example.com>",
        f"{'a' * 65}@example.com",
        f"a@{'b' * 250}.com",
    ):
        errs = await _errors(_EmailForm, {"email": bad}, field("email", Email()))
        assert errs == {"email": ["The email must be a valid email address."]}, bad

    await validate(_EmailForm, {"email": "ada@localhost"}, field("email", Email(allow_local=True)))
    local_bad = await _errors(
        _EmailForm,
        {"email": "ada@localhost/evil"},
        field("email", Email(allow_local=True)),
    )
    assert local_bad == {"email": ["The email must be a valid email address."]}
    custom_errs = await _errors(
        _EmailForm,
        {"email": "bad"},
        field("email", Email(message="Enter a work address.")),
    )
    assert custom_errs == {"email": ["Enter a work address."]}
