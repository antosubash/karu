"""Say in the client's words what is wrong with a chat request's body."""

from __future__ import annotations

from typing import Any

import pydantic
from pydantic_core import ErrorDetails

from karu.i18n._pydantic import translate_pydantic
from karu.i18n._translate import tr
from karu.validation._format import extract_pydantic_errors

__all__ = ["request_errors"]

_TRIGGERS = "submit-message, regenerate-message"
_NO_STATE = "no_state"

#: Errors with their path inside one part.
type _Errors = list[tuple[tuple[Any, ...], ErrorDetails]]


def request_errors(exc: pydantic.ValidationError) -> dict[str, list[str]]:
    """The errors of a body that the Vercel AI SDK's request model refused, by field.

    Pydantic names the two kinds of request and every kind of message part in its paths, which
    the client never sent.
    """
    found = exc.errors(include_url=False)
    kind, loc = found[0]["type"], found[0]["loc"]
    if not loc and kind == "union_tag_not_found":
        return {"trigger": [tr("The {field} field is required.", field="trigger")]}
    if not loc and kind == "union_tag_invalid":
        return {"trigger": [_field_error("trigger", tr("Use one of {values}.", values=_TRIGGERS))]}
    if not loc:  # not JSON, or not an object
        return extract_pydantic_errors(exc, object)[0]

    errors: dict[str, list[str]] = {}
    plain: list[tuple[tuple[Any, ...], ErrorDetails]] = []
    #: The errors of each part, by the kind of part that Pydantic tried.
    parts: dict[tuple[Any, ...], dict[Any, _Errors]] = {}
    for error in found:
        path = error["loc"][1:]  # without the kind of request
        if len(path) >= 5 and path[0] == "messages" and path[2] == "parts":
            parts.setdefault(path[:4], {}).setdefault(path[4], []).append((path[5:], error))
        else:
            plain.append((path, error))
    for where, tried in parts.items():
        meant = _meant(list(tried.values()))
        if meant:
            plain.extend(((*where, *path), error) for path, error in _one_approval(meant))
        else:
            name = ".".join(map(str, where))
            reason = tr("Send a type, such as text, and the fields of that type.")
            errors[name] = [_field_error(name, reason)]
    for path, error in plain:
        name = ".".join(map(str, path))
        if error["type"] == "missing":
            message = tr("The {field} field is required.", field=name)
        else:
            message = _field_error(name, _reason(path, error))
        errors.setdefault(name, []).append(message)
    return errors


def _wrong(found: _Errors, field: str) -> bool:
    return any(path == (field,) for path, _ in found)


def _meant(tried: list[_Errors]) -> _Errors:
    """The errors of the kind of part that was meant; none if that can't be told.

    Pydantic AI tells kinds of part apart by ``type``, and the kinds of a tool part by ``state``.
    """
    typed = [found for found in tried if not _wrong(found, "type")]
    if len(typed) > 1:
        typed = [found for found in typed if not _wrong(found, "state")] or typed
    if len(typed) == 1:
        return typed[0]
    if not typed:
        return []
    # Several kinds still fit, such as a tool part without a state: what all of them say.
    shared = [{(path, error["type"]) for path, error in found} for found in typed[1:]]
    common = [
        # Each kind names only its own state, so no one of their messages is right.
        (path, {**error, "type": _NO_STATE} if path == ("state",) else error)
        for path, error in typed[0]
        if all((path, error["type"]) in other for other in shared)
    ]
    return common or min(typed, key=_misfit)


def _misfit(found: _Errors) -> tuple[int, int]:
    """How badly a kind of part fits: fields it doesn't have, then errors."""
    return sum(error["type"] == "extra_forbidden" for _, error in found), len(found)


def _one_approval(found: _Errors) -> _Errors:
    """``found`` with the errors of one of the two shapes of ``approval``, the closer one."""
    plain: _Errors = []
    shapes: dict[Any, _Errors] = {}
    for path, error in found:
        if len(path) >= 2 and path[0] == "approval":
            shapes.setdefault(path[1], []).append((("approval", *path[2:]), error))
        else:
            plain.append((path, error))
    if shapes:  # on a tie the later one, an answered approval, which is what a client sends
        plain += min(reversed(shapes.values()), key=len)
    return plain


def _reason(path: tuple[Any, ...], error: ErrorDetails) -> str:
    if error["type"] == _NO_STATE:
        return tr("This kind of part has no such state.")
    if error["type"] == "model_type":  # Pydantic's message names its own class
        return translate_pydantic("dict_type", None, "Input should be a valid dictionary")
    return translate_pydantic(error["type"], error.get("ctx"), error["msg"])


def _field_error(field: str, message: str) -> str:
    return tr("The {field} field: {message}", field=field, message=message)
