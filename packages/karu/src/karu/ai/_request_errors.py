"""Say in the client's words what is wrong with a chat request's body."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pydantic

from karu.i18n._pydantic import translate_pydantic
from karu.i18n._translate import tr
from karu.validation._format import extract_pydantic_errors

__all__ = ["request_errors"]

_TRIGGERS = "submit-message, regenerate-message"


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
    plain: list[tuple[Sequence[Any], Any]] = []
    #: The errors of each part, by the kind of part that Pydantic tried.
    parts: dict[tuple[Any, ...], dict[Any, list[tuple[Sequence[Any], Any]]]] = {}
    for error in found:
        path = error["loc"][1:]  # without the kind of request
        if len(path) >= 5 and path[0] == "messages" and path[2] == "parts":
            tried = parts.setdefault(tuple(path[:4]), {})
            tried.setdefault(path[4], []).append(((*path[:4], *path[5:]), error))
        else:
            plain.append((path, error))
    for where, tried in parts.items():
        # The kinds whose "type" is the one that was sent.
        meant = [
            found_in
            for found_in in tried.values()
            if all(path[len(where) :] != ("type",) for path, _ in found_in)
        ]
        if len(meant) == 1:
            plain.extend(meant[0])
        else:
            name = ".".join(map(str, where))
            errors[name] = [
                _field_error(name, tr("Send a type, such as text, and the fields of that type."))
            ]
    for path, error in plain:
        name = ".".join(map(str, path))
        if error["type"] == "missing":
            message = tr("The {field} field is required.", field=name)
        else:
            reason = translate_pydantic(error["type"], error.get("ctx"), error["msg"])
            message = _field_error(name, reason)
        errors.setdefault(name, []).append(message)
    return errors


def _field_error(field: str, message: str) -> str:
    return tr("The {field} field: {message}", field=field, message=message)
