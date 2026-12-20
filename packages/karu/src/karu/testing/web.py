"""Fluent TestResponse assertions wrapping httpx.Response without bare asserts."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Self

import httpx

__all__ = ["TestResponse"]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_MISSING: Any = object()


def _strip_html(raw: str) -> str:
    unescaped = html.unescape(_HTML_TAG_RE.sub(" ", raw))
    return _WS_RE.sub(" ", unescaped).strip()


def _resolve_json_path(data: Any, path: str) -> Any:
    current = data
    for segment in path.split("."):
        if isinstance(current, Mapping):
            if segment not in current:
                raise AssertionError(f"JSON path {path!r} missing key {segment!r} in {current!r}.")
            current = current[segment]
        elif isinstance(current, Sequence) and not isinstance(current, (str, bytes, bytearray)):
            try:
                idx = int(segment)
            except ValueError as exc:
                raise AssertionError(
                    f"JSON path {path!r} expected integer index, got {segment!r}."
                ) from exc
            try:
                current = current[idx]
            except IndexError as exc:
                raise AssertionError(
                    f"JSON path {path!r} index {idx} out of range (len={len(current)})."
                ) from exc
        else:
            type_name = type(current).__name__
            raise AssertionError(
                f"JSON path {path!r} cannot traverse segment {segment!r} on {type_name}."
            )
    return current


class TestResponse:
    """Fluent assertion wrapper over an httpx.Response returned by TestClient."""

    __test__ = False

    def __init__(
        self,
        response: httpx.Response,
        *,
        session_data: Mapping[str, Any] | None = None,
    ) -> None:
        self._response = response
        self._session_data: dict[str, Any] | None = (
            dict(session_data) if session_data is not None else None
        )

    @property
    def raw(self) -> httpx.Response:
        return self._response

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def headers(self) -> httpx.Headers:
        return self._response.headers

    @property
    def text(self) -> str:
        return self._response.text

    @property
    def content(self) -> bytes:
        return self._response.content

    @property
    def cookies(self) -> httpx.Cookies:
        return self._response.cookies

    def json(self) -> Any:
        return self._response.json()

    def assert_status(self, code: int) -> Self:
        if self._response.status_code != code:
            body = self._response.text[:300]
            raise AssertionError(
                f"Expected HTTP status {code}, got {self._response.status_code}. Body: {body!r}"
            )
        return self

    def assert_ok(self) -> Self:
        return self.assert_status(200)

    def assert_created(self) -> Self:
        return self.assert_status(201)

    def assert_no_content(self) -> Self:
        return self.assert_status(204)

    def assert_not_found(self) -> Self:
        return self.assert_status(404)

    def assert_forbidden(self) -> Self:
        return self.assert_status(403)

    def assert_unauthorized(self) -> Self:
        return self.assert_status(401)

    def assert_redirect(self, location: str | None = None, *, status: int | None = None) -> Self:
        actual_status = self._response.status_code
        if status is not None and actual_status != status:
            raise AssertionError(f"Expected redirect status {status}, got {actual_status}.")
        if status is None and actual_status not in (301, 302, 303, 307, 308):
            raise AssertionError(f"Expected a 3xx redirect status, got {actual_status}.")
        if (
            location is not None
            and (actual_loc := self._response.headers.get("location")) != location
        ):
            from karu.testing._helpers import redirect_location_matches as _match

            try:
                req_url: httpx.URL | None = self._response.request.url
            except RuntimeError:
                req_url = None
            if not _match(location, actual_loc, req_url):
                raise AssertionError(
                    f"Expected redirect Location {location!r}, got {actual_loc!r}."
                )
        return self

    def assert_header(self, name: str, value: str | None = None) -> Self:
        if name not in self._response.headers:
            raise AssertionError(f"Expected response header {name!r} to be present.")
        if value is not None and (actual := self._response.headers.get(name)) != value:
            raise AssertionError(f"Expected header {name!r} to equal {value!r}, got {actual!r}.")
        return self

    def assert_cookie(self, name: str, value: str | None = None) -> Self:
        found: str | None = None
        for header_val in self._response.headers.get_list("set-cookie"):
            pair = header_val.split(";", 1)[0]
            cookie_name, sep, cookie_val = pair.partition("=")
            if sep and cookie_name.strip() == name:
                found = cookie_val.strip()
        if found is None and name in self._response.cookies:
            found = self._response.cookies.get(name)
        if found is None:
            raise AssertionError(f"Expected response cookie {name!r} to be present.")
        if value is not None and found != value:
            raise AssertionError(f"Expected cookie {name!r} to equal {value!r}, got {found!r}.")
        return self

    def assert_see(self, needle: str) -> Self:
        if needle not in self._response.text:
            raise AssertionError(f"Expected response body to contain {needle!r}.")
        return self

    def assert_dont_see(self, needle: str) -> Self:
        if needle in self._response.text:
            raise AssertionError(f"Did not expect response body to contain {needle!r}.")
        return self

    def assert_see_text(self, needle: str) -> Self:
        visible = _strip_html(self._response.text)
        if needle not in visible:
            raise AssertionError(f"Expected visible response text to contain {needle!r}.")
        return self

    def assert_dont_see_text(self, needle: str) -> Self:
        visible = _strip_html(self._response.text)
        if needle in visible:
            raise AssertionError(f"Did not expect visible response text to contain {needle!r}.")
        return self

    def assert_see_text_in_order(self, items: Sequence[str]) -> Self:
        visible = _strip_html(self._response.text)
        cursor = 0
        for item in items:
            pos = visible.find(item, cursor)
            if pos == -1:
                raise AssertionError(
                    f"Expected visible text sequence {list(items)!r} in order; "
                    f"missing {item!r} after position {cursor}."
                )
            cursor = pos + len(item)
        return self

    def assert_json(self, expected: Any) -> Self:
        actual = self.json()
        if actual != expected:
            raise AssertionError(f"Expected JSON {expected!r}, got {actual!r}.")
        return self

    def assert_json_path(self, path: str, expected: Any) -> Self:
        actual = _resolve_json_path(self.json(), path)
        if actual != expected:
            raise AssertionError(f"Expected JSON path {path!r} == {expected!r}, got {actual!r}.")
        return self

    def assert_json_count(self, count: int, path: str | None = None) -> Self:
        target = self.json() if path is None else _resolve_json_path(self.json(), path)
        if not isinstance(target, (Mapping, Sequence)) or isinstance(
            target, (str, bytes, bytearray)
        ):
            type_name = type(target).__name__
            raise AssertionError(
                f"Expected collection at JSON path {path or '<root>'!r}, got {type_name}."
            )
        actual = len(target)
        if actual != count:
            raise AssertionError(
                f"Expected JSON count {count} at {path or '<root>'!r}, got {actual}."
            )
        return self

    def assert_successful_precognition(self) -> Self:
        self.assert_no_content()
        self.assert_header("Precognition", "true")
        self.assert_header("Precognition-Success", "true")
        return self

    def assert_validation_errors(
        self,
        fields: str | Sequence[str] | Mapping[str, str] | None = None,
        *,
        status: int = 422,
        bag: str = "default",
    ) -> Self:
        errors: Mapping[str, Any] | None = None
        ctype = self._response.headers.get("content-type", "").lower()
        if "json" in ctype or self._response.status_code == status:
            self.assert_status(status)
            body = self.json()
            if not isinstance(body, Mapping) or not isinstance(body.get("errors"), Mapping):
                raise AssertionError(f"Expected validation errors dict in JSON body, got {body!r}.")
            errors = body["errors"]
        elif self._session_data is not None:
            bags = self._session_data.get("_errors")
            if isinstance(bags, Mapping) and isinstance(bags.get(bag), Mapping):
                errors = bags[bag]
        if errors is None:
            raise AssertionError(f"Expected validation errors in bag {bag!r}, found none.")
        if isinstance(fields, str):
            expected_keys: list[str] = [fields]
        elif fields is not None:
            expected_keys = list(fields)
        else:
            return self
        for key in expected_keys:
            if key not in errors or not errors[key]:
                raise AssertionError(
                    f"Expected validation error for {key!r}; actual keys: {sorted(errors.keys())}."
                )
            if isinstance(fields, Mapping):
                needle = fields[key]
                if not any(needle in str(msg) for msg in errors[key]):
                    raise AssertionError(
                        f"Expected error for {key!r} to contain {needle!r}; got {errors[key]!r}."
                    )
        return self

    def assert_session_has(self, key: str, value: Any = _MISSING) -> Self:
        if self._session_data is None:
            raise AssertionError("No session snapshot attached to this TestResponse.")
        if key not in self._session_data:
            keys = sorted(self._session_data.keys())
            raise AssertionError(f"Expected session to contain key {key!r}; keys={keys}.")
        if value is not _MISSING and self._session_data[key] != value:
            raise AssertionError(
                f"Expected session[{key!r}] == {value!r}, got {self._session_data[key]!r}."
            )
        return self

    def inertia_page(self) -> dict[str, Any]:
        """Decode and return the Inertia page payload from a JSON or HTML response."""
        from karu.testing._inertia import extract_inertia_page

        return extract_inertia_page(self._response)

    def assert_inertia(self, component: str | None = None) -> Any:
        """Decode an Inertia JSON or HTML response and return an AssertableInertia builder."""
        from karu.testing._inertia import AssertableInertia, extract_inertia_page

        assertion = AssertableInertia(extract_inertia_page(self._response))
        if component is not None:
            assertion.component(component)
        return assertion
