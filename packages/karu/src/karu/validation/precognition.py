"""Precognition protocol helpers, short-circuit exception, and middleware."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from karu.i18n._translate import translate_detail
from karu.middleware.base import Next
from karu.validation.errors import ValidationError
from karu.web.request import Request
from karu.web.response import Response, json_response, no_content

__all__ = [
    "FieldSelection",
    "HandlePrecognition",
    "PrecognitionShortCircuit",
    "filter_precognition_errors",
    "is_precognition_request",
    "parse_validate_only",
    "precognition_success_response",
]


def precognition_success_response() -> Response:
    """Return a 204 No Content response confirming a valid Precognition request."""
    return no_content(headers={"Precognition": "true", "Precognition-Success": "true"})


class PrecognitionShortCircuit(Exception):  # noqa: N818 - control-flow signal, not an error
    """Control-flow signal aborting a handler right after valid Precognition validation."""

    def __init__(self, response: Response | None = None) -> None:
        self.response: Response = (
            response if response is not None else precognition_success_response()
        )
        super().__init__("Precognition validation passed.")


def is_precognition_request(request: Request) -> bool:
    """Return True when the matched route opts into Precognition and the header is set."""
    if not bool(getattr(request, "precognitive", False)):
        return False
    return request.headers.get("precognition", "").strip().lower() == "true"


def parse_validate_only(request: Request) -> tuple[str, ...] | None:
    """Parse Precognition-Validate-Only header into a tuple of field names/patterns."""
    raw = request.headers.get("precognition-validate-only", "").strip()
    if not raw:
        return None
    fields = tuple(part.strip() for part in raw.split(",") if part.strip())
    return fields or None


_END: Any = object()  # marks the end of a requested path


class FieldSelection:
    """The fields that a client asked to validate: dotted paths, with ``*`` for any one segment.

    The header is the client's to choose, so the paths are kept as a tree. Looking up a field
    then takes as long as the field is deep, however many paths there are.
    """

    def __init__(self, patterns: Iterable[str]) -> None:
        self._tree: dict[Any, Any] = {}
        for pattern in patterns:
            node = self._tree
            for segment in pattern.split("."):
                node = node.setdefault(segment, {})
            node[_END] = {}

    def _find(self, path: str) -> tuple[bool, bool]:
        """Return whether a requested field is at or above ``path``, and whether one is below."""
        nodes = [self._tree]
        for segment in path.split("."):
            nodes = [node[key] for node in nodes for key in {segment, "*"} if key in node]
            if any(_END in node for node in nodes):
                return True, False
        return False, bool(nodes)

    def includes(self, path: str) -> bool:
        """Return True if ``path`` is, or is inside, a requested field."""
        return self._find(path)[0]

    def has_inside(self, path: str) -> bool:
        """Return True if a requested field is inside ``path``."""
        return path == "__root__" or self._find(path)[1]


def filter_precognition_errors(
    errors: Mapping[str, Sequence[str]],
    validate_only: Sequence[str] | None,
    *,
    unchecked: Collection[str] = (),
) -> dict[str, list[str]]:
    """Filter validation errors to fields requested by Precognition-Validate-Only.

    ``unchecked`` names the failed paths whose nested fields may not have been checked. Their
    errors are kept when a requested field is inside them.
    """
    if validate_only is None:
        return {path: list(messages) for path, messages in errors.items()}
    selection = FieldSelection(validate_only)
    return {
        path: list(messages)
        for path, messages in errors.items()
        if selection.includes(path) or (path in unchecked and selection.has_inside(path))
    }


class HandlePrecognition:
    """Middleware translating Precognition validation outcomes into 204 or 422 responses."""

    async def handle(self, request: Request, next: Next) -> Response:
        if not is_precognition_request(request):
            return await next(request)
        validate_only = parse_validate_only(request)
        try:
            resp: Response = await next(request)
        except PrecognitionShortCircuit as signal:
            return signal.response
        except ValidationError as exc:
            filtered = (
                exc.errors  # validate() has already filtered them
                if exc.precognitive
                else filter_precognition_errors(exc.errors, validate_only)
            )
            if not filtered:
                return precognition_success_response()
            return json_response(
                {"message": translate_detail(exc), "errors": filtered},
                status=422,
                headers={"Precognition": "true"},
            )
        if "precognition" not in resp.headers:
            resp = resp.with_header("Precognition", "true")
        return resp
