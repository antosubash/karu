"""JSON and validation-error assertions mixed into ``TestResponse``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Self

import httpx

from karu.testing._json_paths import (
    JsonPath,
    contains_fragment,
    format_path,
    is_json_subset,
    resolve_path,
)

__all__ = ["JsonAssertions"]


class JsonAssertions:
    """``assert_json*`` and ``assert_validation_errors`` for ``TestResponse``."""

    _response: httpx.Response
    _session_data: dict[str, Any] | None

    def json(self) -> Any:
        return self._response.json()

    def assert_status(self, code: int) -> Self:  # pragma: no cover - provided by TestResponse
        raise NotImplementedError

    def assert_json(self, expected: Any) -> Self:
        """Assert the whole JSON body equals ``expected`` (see ``assert_json_subset``)."""
        actual = self.json()
        if actual != expected:
            raise AssertionError(f"Expected JSON {expected!r}, got {actual!r}.")
        return self

    def assert_json_subset(self, expected: Any, path: JsonPath | None = None) -> Self:
        """Assert ``expected`` is a recursive subset of the body (or of the value at ``path``).

        Objects may carry extra keys; lists must match element-wise with equal length.
        """
        actual = self.json() if path is None else resolve_path(self.json(), path)
        if not is_json_subset(expected, actual):
            raise AssertionError(
                f"Expected JSON at {format_path(path)!r} to contain {expected!r}, got {actual!r}."
            )
        return self

    def assert_json_fragment(self, fragment: Mapping[str, Any]) -> Self:
        """Assert some object anywhere in the body contains ``fragment`` (Laravel-style)."""
        body = self.json()
        if not contains_fragment(fragment, body):
            raise AssertionError(f"Expected JSON fragment {fragment!r} somewhere in {body!r}.")
        return self

    def assert_json_path(self, path: JsonPath, expected: Any) -> Self:
        """Assert the value at ``path`` (``"a.b.0"``, ``r"errors.x\\.y"`` or ``["a", "b.c"]``)."""
        actual = resolve_path(self.json(), path)
        if actual != expected:
            raise AssertionError(
                f"Expected JSON path {format_path(path)!r} == {expected!r}, got {actual!r}."
            )
        return self

    def assert_json_missing_path(self, path: JsonPath) -> Self:
        try:
            found = resolve_path(self.json(), path)
        except AssertionError:
            return self
        raise AssertionError(f"Expected JSON path {format_path(path)!r} to be absent: {found!r}.")

    def assert_json_count(self, count: int, path: JsonPath | None = None) -> Self:
        target = self.json() if path is None else resolve_path(self.json(), path)
        if not isinstance(target, (Mapping, Sequence)) or isinstance(
            target, (str, bytes, bytearray)
        ):
            type_name = type(target).__name__
            raise AssertionError(
                f"Expected collection at JSON path {format_path(path)!r}, got {type_name}."
            )
        actual = len(target)
        if actual != count:
            raise AssertionError(
                f"Expected JSON count {count} at {format_path(path)!r}, got {actual}."
            )
        return self

    def _json_errors(self, status: int, response_key: JsonPath | None) -> Mapping[str, Any]:
        self.assert_status(status)
        body = self.json()
        errors: Any = body
        if response_key is not None:
            try:
                errors = resolve_path(body, response_key)
            except AssertionError:
                errors = None
        if not isinstance(errors, Mapping):
            raise AssertionError(
                f"Expected validation errors dict at {format_path(response_key)!r} in JSON body, "
                f"got {body!r}."
            )
        return errors

    def assert_validation_errors(
        self,
        fields: str | Sequence[str] | Mapping[str, str] | None = None,
        *,
        status: int = 422,
        bag: str = "default",
        response_key: JsonPath | None = "errors",
    ) -> Self:
        """Assert validation errors in the JSON body (at ``response_key``) or the flashed bag.

        ``response_key`` locates the errors map for custom envelopes (``"error.fields"``,
        ``["meta", "errors"]``, or ``None`` when the body itself is the map).
        """
        errors: Mapping[str, Any] | None = None
        ctype = self._response.headers.get("content-type", "").lower()
        if "json" in ctype or self._response.status_code == status:
            errors = self._json_errors(status, response_key)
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
                messages = errors[key] if isinstance(errors[key], list) else [errors[key]]
                if not any(needle in str(msg) for msg in messages):
                    raise AssertionError(
                        f"Expected error for {key!r} to contain {needle!r}; got {errors[key]!r}."
                    )
        return self
