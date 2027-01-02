"""Fluent TestResponse assertions wrapping httpx2.Response without bare asserts."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Self

import httpx2

from karu.testing._json_assert import JsonAssertions
from karu.testing._sse import SSEParser, split_lines

__all__ = ["TestResponse"]

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_NOISE_RE = re.compile(r"<(style|script)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_BODY_RE = re.compile(r"<body\b[^>]*>(.*?)</body>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")
_MISSING: Any = object()


def _strip_html(raw: str) -> str:
    unescaped = html.unescape(_HTML_TAG_RE.sub(" ", raw))
    return _WS_RE.sub(" ", unescaped).strip()


def _extract_html_error(raw: str, *, limit: int = 300) -> str:
    """Return a concise plain-text summary of an HTML error page, skipping style/script blocks."""
    cleaned = _HTML_NOISE_RE.sub(" ", raw)
    body_match = _HTML_BODY_RE.search(cleaned)
    text = _strip_html(body_match.group(1)) if body_match is not None else ""
    if not text:
        text = _strip_html(cleaned)
    return (text or raw)[:limit]


class TestResponse(JsonAssertions):
    """Fluent assertion wrapper over an httpx2.Response returned by TestClient."""

    __test__ = False

    def __init__(
        self,
        response: httpx2.Response,
        *,
        session_data: Mapping[str, Any] | None = None,
        hint: str | None = None,
    ) -> None:
        self._response = response
        self._hint = hint
        self._session_data: dict[str, Any] | None = (
            dict(session_data) if session_data is not None else None
        )

    @property
    def raw(self) -> httpx2.Response:
        return self._response

    @property
    def status_code(self) -> int:
        return self._response.status_code

    @property
    def headers(self) -> httpx2.Headers:
        return self._response.headers

    @property
    def text(self) -> str:
        return self._response.text

    @property
    def content(self) -> bytes:
        return self._response.content

    @property
    def cookies(self) -> httpx2.Cookies:
        return self._response.cookies

    def diagnostics(self) -> str:
        """Status-failure context: ``X-Karu-Reason``, redirect target and a body excerpt."""
        hdrs = self._response.headers
        parts: list[str] = []
        for name in ("x-karu-reason", "location", "x-inertia-location", "x-csrf-error"):
            if (value := hdrs.get(name)) is not None:
                parts.append(f"{name.title()}: {value}")
        try:
            raw_text = self._response.text
        except httpx2.ResponseNotRead:
            raw_text = ""
        if raw_text:
            content_type = hdrs.get("content-type", "").lower()
            if self._response.status_code >= 400 and "text/html" in content_type:
                body = _extract_html_error(raw_text)
            else:
                body = raw_text[:300]
            if body:
                parts.append(f"Body: {body!r}")
        if self._hint is not None:
            parts.append(f"Hint: {self._hint}")
        return f" [{'; '.join(parts)}]" if parts else ""

    def assert_status(self, code: int) -> Self:
        if self._response.status_code != code:
            raise AssertionError(
                f"Expected HTTP status {code}, got {self._response.status_code}."
                f"{self.diagnostics()}"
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

    def assert_unprocessable(self) -> Self:
        return self.assert_status(422)

    def assert_redirect(self, location: str | None = None, *, status: int | None = None) -> Self:
        actual_status = self._response.status_code
        if status is not None and actual_status != status:
            raise AssertionError(
                f"Expected redirect status {status}, got {actual_status}.{self.diagnostics()}"
            )
        if status is None and actual_status not in (301, 302, 303, 307, 308):
            raise AssertionError(
                f"Expected a 3xx redirect status, got {actual_status}.{self.diagnostics()}"
            )
        if (
            location is not None
            and (actual_loc := self._response.headers.get("location")) != location
        ):
            from karu.testing._helpers import redirect_location_matches as _match

            try:
                req_url: httpx2.URL | None = self._response.request.url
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

    def chat_text(self) -> str:
        """The answer of an ``ai.chat()`` stream, with its pieces joined.

        ``assert_see()`` reads the raw stream, where the answer is split into many events. After
        ``client.stream()``, call ``await res.aread()`` first.
        """
        parser = SSEParser()
        pieces: list[str] = []
        chunks = 0
        for line in split_lines(self._response.text)[:-1]:
            event = parser.feed(line)
            if event is None or event.data == "[DONE]":
                continue
            try:
                chunk = event.json()
            except ValueError:
                continue
            if not isinstance(chunk, dict) or "type" not in chunk:
                continue
            chunks += 1
            if chunk["type"] == "error":
                raise AssertionError(f"The chat stream failed: {chunk.get('errorText')}")
            if chunk["type"] == "text-delta":
                pieces.append(chunk["delta"])
        if not chunks:
            raise AssertionError(f"Expected an ai.chat() stream.{self.diagnostics()}")
        return "".join(pieces)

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

    def assert_successful_precognition(self) -> Self:
        self.assert_no_content()
        self.assert_header("Precognition", "true")
        self.assert_header("Precognition-Success", "true")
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

    def two_factor_code(self, app: Any) -> str:
        """Return the current 6-digit TOTP code for a pending 2FA setup in this response."""
        from karu.auth.two_factor import TWO_FACTOR_SETUP_KEY, decrypt_pending_setup_code

        if self._session_data is None:
            raise AssertionError("No session snapshot attached to this TestResponse.")
        payload = self._session_data.get(TWO_FACTOR_SETUP_KEY)
        if not isinstance(payload, str) or not payload:
            raise AssertionError("No pending two-factor setup was found in the response session.")
        encrypter = getattr(app, "encrypter", None)
        if encrypter is None:
            raise AssertionError("App has no encrypter configured to decrypt pending 2FA setup.")
        return decrypt_pending_setup_code(encrypter, payload, at=app.clock.now())
