"""Slotted Request extension mixin for session, decrypted cookies, and validation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from karu.app import App

__all__ = ["RequestExtMixin"]


class RequestExtMixin:
    """Slotted helper methods mixed into Request to keep web/request.py modular and compact."""

    __slots__ = ()

    if TYPE_CHECKING:
        _app: Any
        _session: Any
        _vary: tuple[str, ...]
        _precognitive: bool
        _request_id: str
        _cookies: dict[str, str] | None
        _form_data: Any
        _after_response: list[Any]
        _background_tasks: list[Any]

    @property
    def app(self) -> App:
        """The owning :class:`karu.App` (``None`` only for bare unit-built requests)."""
        return cast("App", self._app)

    @property
    def request_id(self) -> str:
        return str(getattr(self, "_request_id", ""))

    @property
    def session(self) -> Any:
        return getattr(self, "_session", None)

    @property
    def reason(self) -> str | None:
        """Machine-readable cause of a framework-guard response (see ``X-Karu-Reason``)."""
        return getattr(self, "_reason", None)

    def set_reason(self, code: str) -> None:
        """Record why a guard short-circuited; the first reason wins."""
        if getattr(self, "_reason", None) is None:
            object.__setattr__(self, "_reason", code)

    @property
    def vary(self) -> tuple[str, ...]:
        """Request headers that decided what this response says."""
        return getattr(self, "_vary", ())

    def add_vary(self, header: str) -> None:
        """Name ``header`` in the ``Vary`` header of whatever answers, error pages included."""
        object.__setattr__(self, "_vary", (*self.vary, header))

    def same_for_everyone(self) -> None:
        """Say that the visitor and their language don't matter, as for a script or an image."""
        kept = tuple(h for h in self.vary if h.lower() not in ("cookie", "accept-language"))
        object.__setattr__(self, "_vary", kept)

    @property
    def precognitive(self) -> bool:
        return bool(getattr(self, "_precognitive", False))

    def attach_session(self, session: Any) -> None:
        object.__setattr__(self, "_session", session)

    def replace_cookies(self, cookies: Mapping[str, str]) -> None:
        """Replace cached parsed cookies after EncryptCookies decrypts/drops values."""
        object.__setattr__(self, "_cookies", dict(cookies))

    def old(self, key: str, default: Any = None) -> Any:
        sess = self.session
        if sess is None:
            return default
        return sess.old(key, default)

    def errors(self, bag: str = "default") -> dict[str, list[str]]:
        sess = self.session
        if sess is None:
            return {}
        result: dict[str, list[str]] = sess.errors(bag)
        return result

    def user[U](self, cls: type[U] | None = None) -> U | Any | None:
        """Return the authenticated user bound to the active UnitScope, if any."""
        from karu.auth.via import user as scope_user

        return scope_user(cls)

    async def validate[T](self, cls: type[T], *inline_rules: Any, bag: str = "default") -> T:
        """Validate request body/input against cls (two-phase Pydantic v2 + async rules)."""
        from karu.validation.validator import validate_request

        return await validate_request(self, cls, *inline_rules, bag=bag, query_only=False)

    async def validate_query[T](self, cls: type[T], *inline_rules: Any, bag: str = "default") -> T:
        """Validate only URL query parameters against cls."""
        from karu.validation.validator import validate_request

        return await validate_request(self, cls, *inline_rules, bag=bag, query_only=True)

    async def close(self) -> None:
        """Close cached multipart form data and release temporary upload files."""
        form = getattr(self, "_form_data", None)
        if form is not None:
            object.__setattr__(self, "_form_data", None)
            await form.close()

    def pop_after_response(self) -> list[Any]:
        hooks: list[Any] = getattr(self, "_after_response", [])
        object.__setattr__(self, "_after_response", [])
        return hooks

    def pop_background_tasks(self) -> list[Any]:
        tasks: list[Any] = getattr(self, "_background_tasks", [])
        object.__setattr__(self, "_background_tasks", [])
        return tasks
