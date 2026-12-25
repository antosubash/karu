"""A validation error says which field is wrong and why, but not what was sent, in every place
that shows the text of an error."""

from __future__ import annotations

import enum
import io
import json
import logging
import pprint
import sys
import time
import traceback
from typing import Annotated, Any, Literal

import pytest
from console_helpers import console_ctx
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, ValidationError
from pydantic_core import PydanticCustomError, PydanticSerializationError

import karu
from karu import App, Options, Routes
from karu.config import LogConfig, read_testing_env
from karu.log.logger import create_logger
from karu.log.scrubber import REDACTED, scrub_value
from karu.log.stdlib import RedactingFormatter
from karu.queue import Worker, job
from karu.queue.commands import QueueFailedCommand, QueueShowCommand
from karu.routing import Router
from karu.schedule import Schedule
from karu.schedule.commands import ScheduleRunCommand
from karu.testing import TestClient
from karu.web import Request, Response

SENT = "t0ps3cret"


class _Order(BaseModel):
    number: int
    size: int = 1


def _refuse(value: Any = f"see {SENT}") -> None:
    _Order.model_validate({"number": value, "size": "big " + SENT})


def _error(value: Any = f"see {SENT}") -> ValidationError:
    with pytest.raises(ValidationError) as refused:
        _refuse(value)
    return refused.value


def _is_clean_and_useful(shown: str) -> None:
    assert SENT not in shown
    assert "number" in shown
    assert "type=int_parsing" in shown
    assert "input_type=str" in shown


class _Lines:
    """Shown on several lines, one of which looks like the end of the value."""

    def __repr__(self) -> str:
        return f"Lines(\n  a, input_type=x,\n  {SENT}\n)"


@pytest.mark.parametrize(
    "value",
    [
        f"it's {SENT}",
        f"{SENT}, input_type=str] {SENT}",
        f"{SENT}\n{SENT}",
        f"]{SENT}[",
        {"text": SENT},
        [SENT, {SENT}],
        SENT.encode(),
        _Lines(),
    ],
)
def test_the_value_is_left_out_and_the_rest_stays(value: Any) -> None:
    shown = scrub_value(str(_error(value)))
    assert SENT not in shown
    assert shown.startswith("2 validation errors for _Order\nnumber\n  Input should be ")
    assert f"input_value={REDACTED}, input_type={type(value).__name__}]" in shown
    assert "\nsize\n  Input should be a valid integer, unable to parse" in shown


def test_a_tag_that_no_model_has_is_left_out() -> None:
    class Card(BaseModel):
        kind: Literal["card"]

    class Cash(BaseModel):
        kind: Literal["cash"]

    either = TypeAdapter(Annotated[Card | Cash, Field(discriminator="kind")])
    with pytest.raises(ValidationError) as refused:
        either.validate_python({"kind": f"it's\n{SENT}"})
    error = refused.value
    shown = scrub_value(str(error))
    assert SENT not in shown
    assert f"Input tag '{REDACTED}' found using 'kind' does not match any of the expected" in shown
    for text in (repr({"error": str(error)}), repr(repr(str(error))), repr(error.errors())):
        shown = scrub_value(text)
        assert SENT not in shown
        assert "found using" in shown
    for details in (error.errors(), error.errors(include_input=False)):
        assert SENT not in str(scrub_value(details))
        assert SENT not in scrub_value(f"bad: {details}")


def test_an_error_inside_another_text_is_covered_too() -> None:
    error = _error()
    group = ExceptionGroup("both", [error, ValueError(str(error))])
    for text in (
        json.dumps({"error": str(error)}),
        repr([str(error)]),
        "".join(traceback.format_exception(group)),
    ):
        _is_clean_and_useful(scrub_value(text))


def test_a_text_that_was_cut_off_shows_nothing_of_the_value() -> None:
    text = str(_error())
    for length in range(len(text)):
        assert SENT[:3] not in scrub_value(text[:length])


def test_the_details_of_an_error_are_covered_too() -> None:
    (number, _size) = scrub_value(_error().errors())
    assert number["loc"] == ("number",)
    assert number["type"] == "int_parsing"
    assert number["input"] == REDACTED
    assert scrub_value({"type": "text", "input": "kept"}) == {"type": "text", "input": "kept"}


@pytest.mark.parametrize("value", [f"it's {SENT}", {"a": [SENT, {"b": SENT}]}, [SENT], 'a"' + SENT])
def test_the_details_of_an_error_in_a_text_are_covered_too(value: Any) -> None:
    error = _error(value)
    for text in (
        f"bad: {error.errors()}",
        error.json(),
        json.dumps(error.json()),
        error.json(indent=2),
    ):
        shown = scrub_value(text)
        assert SENT not in shown
        assert "number" in shown
        assert "Input should be a valid" in shown


def _custom_error(value: Any) -> ValidationError:
    def refuse(_value: Any) -> None:
        raise PydanticCustomError("literal_error_of_mine", "not one of ours")

    with pytest.raises(ValidationError) as refused:
        TypeAdapter(Annotated[Any, AfterValidator(refuse)]).validate_python(value)
    return refused.value


class _Currency(enum.Enum):
    SECRET = f"see {SENT}"


@pytest.mark.parametrize(
    "value",
    [
        SENT,
        _Currency.SECRET,
        _Lines(),
        {"items": [{"a": 1}], **{f"x{n}": n for n in range(30)}, "note": SENT},
        {"note": "call me :) at 5", "x": [1], "y": SENT},
        {"url": "/x", "ctx": {}, "input": 1, "msg": "", "y": SENT},
    ],
)
def test_any_input_is_left_out_of_details_in_a_text(value: Any) -> None:
    codes = TypeAdapter(Literal[tuple(f"C{number}" for number in range(300))])  # ty: ignore[invalid-type-form]
    with pytest.raises(ValidationError) as refused:
        codes.validate_python(value)
    error = refused.value
    texts = [
        str(error.errors()),
        str(error.errors(include_url=False)),
        pprint.pformat(error.errors()),
        pprint.pformat(error.errors(include_url=False)),
        # An error with a type of its own has no url.
        pprint.pformat([*error.errors(), *_custom_error(value).errors()]),
        str([*_custom_error(value).errors(), *error.errors()]),
    ]
    if not isinstance(value, _Lines):
        texts += [error.json(), error.json(indent=2), error.json(include_url=False)]
    for text in texts:
        for form in (text, repr(text), json.dumps(text)):
            shown = scrub_value(f"bad: {form}")
            assert SENT not in shown
            assert REDACTED in shown


def test_the_details_in_a_text_keep_the_field_and_the_reason() -> None:
    shown = scrub_value(f"bad: {_error().errors()}")
    for kept in ("'number'", "'size'", "int_parsing", "Input should be a valid integer"):
        assert kept in shown


def test_an_error_of_a_dump_is_covered_too() -> None:
    with pytest.raises(PydanticSerializationError) as refused:
        TypeAdapter(int).dump_python(SENT, warnings="error")  # ty: ignore[invalid-argument-type]
    shown = scrub_value(str(refused.value))
    assert SENT not in shown
    assert "input_type=str" in shown


@pytest.mark.parametrize(
    "text",
    [
        "    build(name, input_value=value)\n    ^^^^^\nKeyError: missing column price",
        '{"msg":"start, input_value=5","user":"bob","status":500}',
        "{'input': 'kept', 'tag': 'kept'}",
        "{'type': 'text', 'input': 'kept'}",
    ],
)
def test_text_that_only_looks_like_an_error_stays(text: str) -> None:
    assert scrub_value(text) == text


def test_the_search_takes_linear_time() -> None:
    for part in (
        "[input_value=", "[type=a, input_value=a, input_type=", "Input tag '", ", input_type=",
        "[type=", "'input': ", "'loc': 'msg': 'input': ", "'loc': ", "'loc': 'msg': 'input': [",
        "'input': 'url': 'https://errors.pydantic.dev/", ", \\\\\\\\",
    ):  # fmt: skip
        start = time.perf_counter()
        scrub_value(part * 20_000)
        assert time.perf_counter() - start < 2, part


def test_a_log_line_and_its_traceback() -> None:
    out = io.StringIO()
    logger = create_logger(LogConfig(format="json"), stream=out)
    logger.error("refused", error=_error(), exc_info=_error())
    _is_clean_and_useful(out.getvalue())


def test_a_line_of_the_standard_library_log() -> None:
    error = _error()
    record = logging.LogRecord(
        "x", logging.ERROR, "x.py", 1, "refused: %s", (error,), (type(error), error, None)
    )
    _is_clean_and_useful(RedactingFormatter().format(record))


async def test_the_debug_page() -> None:
    async def refuse(_request: Request) -> Response:
        _refuse()
        raise AssertionError

    def routes(r: Router) -> None:
        r.get("/", refuse)

    env = read_testing_env({"APP_DEBUG": "true"})
    async with TestClient(App(Options(env=env, routes=Routes(web=routes)))) as client:
        for accept in ("text/html", "application/json"):
            page = (await client.get("/", headers={"Accept": accept})).text
            _is_clean_and_useful(page)


@job(name="import_order", tries=1)
async def _import_order() -> None:
    _refuse()


async def _printed(app: App, command: Any, *args: str) -> str:
    ctx, out = console_ctx(app, args, command=command, width=300)
    await command.handle(ctx)
    return out.getvalue()


async def test_the_console_on_failed_jobs() -> None:
    app = App(Options(env=read_testing_env({"QUEUE_DRIVER": "memory"}), jobs=(_import_order,)))
    async with app, app.scope():
        await app.queue.dispatch(_import_order())
        await Worker(app.queue, stop_when_empty=True).run()
        (failed,) = await app.queue.failed_jobs()
        _is_clean_and_useful(await _printed(app, QueueShowCommand(), failed.uuid))
        assert SENT not in await _printed(app, QueueFailedCommand(), "--json")
    assert SENT in failed.exception  # code still gets everything


async def test_the_console_on_failed_tasks() -> None:
    def tasks(s: Schedule) -> None:
        s.call(_refuse).every_minute().name("import")

    app = App(Options(env=read_testing_env(), schedule=tasks))
    async with app:
        _is_clean_and_useful(await _printed(app, ScheduleRunCommand()))


class _Import:
    name = "import"
    description = "Import orders."

    async def handle(self, _ctx: Any) -> int:
        _refuse()
        return 0


def test_an_error_that_ends_a_command(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    options = Options(env=read_testing_env(), commands=(_Import(),))
    monkeypatch.setattr(sys, "excepthook", sys.__excepthook__)
    assert karu.run(options, ["import"]) == 1
    printed = capsys.readouterr().err
    _is_clean_and_useful(printed)
    assert "Traceback" in printed
    # A hook of an error tracker still gets the error itself.
    monkeypatch.setattr(sys, "excepthook", lambda *_: None)
    with pytest.raises(ValidationError):
        karu.run(options, ["import"])
