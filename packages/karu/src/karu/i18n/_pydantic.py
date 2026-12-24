"""Translate Pydantic's messages from their templates, such as ``... at least {min_length} ...``."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any, Final, cast, get_args

from pydantic_core import PydanticKnownError
from pydantic_core.core_schema import ErrorType

from karu.i18n._translate import fill, tr, trn

__all__ = ["pydantic_messages", "translate_pydantic"]

_PLURAL_FIELD: Final = "{expected_plural}"
_COUNT_RE: Final = re.compile(r"\{(\w+)\}[^{]*\{expected_plural\}")

# Every value any template needs, so each template can be read without causing the error.
_SAMPLE_CONTEXT: Final[dict[str, Any]] = {
    **dict.fromkeys(
        ("error", "expected", "class_name", "field_type", "pattern", "encoding", "encoding_error"),
        "x",
    ),
    **dict.fromkeys(("expected_schemes", "discriminator", "tag", "expected_tags"), "x"),
    **dict.fromkeys(("min_length", "max_length", "actual_length", "gt", "ge", "lt", "le"), 1),
    **dict.fromkeys(("multiple_of", "max_digits", "decimal_places", "whole_digits"), 1),
    **dict.fromkeys(("tz_expected", "tz_actual", "expected_version"), 1),
}
# Mistakes in the program, or messages Karu shows without Pydantic's own text.
_NOT_FOR_USERS: Final = re.compile(
    r"value_error|assertion_error|recursion_|.*_argument|arguments_type|multiple_argument_values"
    r"|is_instance_of|is_subclass_of|no_such_attribute|needs_python_object|dataclass_exact_type"
    r"|frozen_(?:field|instance)|callable_type|default_factory|iteration_error"
    r"|(?:missing_sentinel|ellipsis)_error|complex_|fraction_"
)
# Pydantic words these differently for JSON input, and offers no public way to list them.
_JSON_TEMPLATES: Final = (
    "Input should be a valid array",
    "Input should be an array or an object",
    "Input should be an object",
    "Input should be null",
    "Input should be a valid duration",
    "Input should be a valid duration, {error}",
)
# A list of choices, as in "'a', 'b' or None" and "1 or 2".
_CHOICE: Final = r"""(?:b?'[^']*'|b?"[^"]*"|-?\d+(?:\.\d+)?|None|True|False)"""
_CHOICES_RE: Final = re.compile(rf"({_CHOICE}(?:, {_CHOICE})*) or ({_CHOICE})")


def _plural_parts(template: str) -> tuple[str, str, str] | None:
    """Return the singular, the plural, and the name of the count, if the template has one."""
    match = _COUNT_RE.search(template)
    if match is None:
        return None
    return template.replace(_PLURAL_FIELD, ""), template.replace(_PLURAL_FIELD, "s"), match[1]


def _translate_choices(choices: str) -> str:
    match = _CHOICES_RE.fullmatch(choices)
    if match is None:
        return choices
    return tr("{choices} or {last}", choices=match[1], last=match[2])


def translate_pydantic(error_type: str, context: Mapping[str, Any] | None, message: str) -> str:
    """Return ``message`` in the current language, or unchanged when it has no translation."""
    values = dict(context or {})
    try:
        known = PydanticKnownError(cast("Any", error_type), values or None)
    except (KeyError, TypeError, ValueError):
        return message  # A custom error type: its text belongs to the app.
    template = known.message_template
    if known.message() != message:
        # Worded for JSON input, with a number written as "1.50", or by a custom error that
        # reuses this type.
        template = next((t for t in (template, *_JSON_TEMPLATES) if fill(t, values) == message), "")
        if not template:
            return tr(message)
    for name, value in values.items():
        if name in ("expected", "expected_schemes") and isinstance(value, str):
            values[name] = _translate_choices(value)
        elif isinstance(value, float) and value.is_integer():
            values[name] = int(value)  # As Pydantic writes it: "greater than 1", not "1.0".
    if "actual_length" in values and values["actual_length"] is None:
        values["actual_length"] = tr("more")  # Pydantic stopped counting: "..., not more".
    parts = _plural_parts(template)
    if parts is None:
        translated, source = tr(template), template
    else:
        singular, plural, count = parts
        n = values.get(count)
        if not isinstance(n, int):
            return message
        translated, source = trn(singular, plural, n), singular if n == 1 else plural
    # Pydantic formats numbers its own way, so its text stands unless there is a translation.
    return message if translated == source else fill(translated, values)


def pydantic_messages() -> Iterator[tuple[str, str | None]]:
    """Yield the singular and plural of each message a person filling in a form can see."""
    for error_type in get_args(ErrorType):
        if _NOT_FOR_USERS.match(error_type):
            continue
        try:
            template = PydanticKnownError(error_type, _SAMPLE_CONTEXT).message_template
        except (KeyError, TypeError, ValueError):
            continue
        parts = _plural_parts(template)
        yield (template, None) if parts is None else parts[:2]
    for template in _JSON_TEMPLATES:
        yield template, None
