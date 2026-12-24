"""Precognition protocol helpers, short-circuit exception, and middleware."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from karu._internal.hostpattern import matches_wildcard
from karu.i18n._translate import translate_detail
from karu.middleware.base import Next
from karu.validation.errors import ValidationError
from karu.web.request import Request
from karu.web.response import Response, json_response, no_content

__all__ = [
    "HandlePrecognition",
    "PrecognitionShortCircuit",
    "filter_precognition_errors",
    "is_precognition_request",
    "parse_validate_only",
    "precognition_field_selected",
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


def precognition_field_selected(path: str, validate_only: Sequence[str] | None) -> bool:
    """Return True if path matches the Precognition-Validate-Only selection (or no filter)."""
    if validate_only is None:
        return True
    for pat in validate_only:
        if path == pat or path.startswith(f"{pat}.") or matches_wildcard(path, pat):
            return True
    return False


def filter_precognition_errors(
    errors: Mapping[str, Sequence[str]],
    validate_only: Sequence[str] | None,
) -> dict[str, list[str]]:
    """Filter validation errors to fields requested by Precognition-Validate-Only."""
    if validate_only is None:
        return {k: list(v) for k, v in errors.items()}
    return {k: list(v) for k, v in errors.items() if precognition_field_selected(k, validate_only)}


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
            filtered = filter_precognition_errors(exc.errors, validate_only)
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
