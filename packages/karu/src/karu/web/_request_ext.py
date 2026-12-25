"""Slotted Request extension mixin for session, decrypted cookies, and validation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from karu.app import App
    from karu.session.session import Session

__all__ = ["RequestExtMixin"]


class UnreadOnShareable(str):
    """A ``Vary`` name for a cookie that a ``shareable()`` route never gets to read.

    It goes again when the route turns out to be one. Other ``Vary`` entries stay, since the
    code that added them may have read the cookie already.
    """

    __slots__ = ()


class RequestExtMixin:
    """Slotted helper methods mixed into Request to keep web/request.py modular and compact."""

    __slots__ = (
        "_after_response", "_app", "_background_tasks", "_cookies", "_error_views", "_form_data",
        "_is_shareable", "_precognitive", "_reason", "_request_id", "_session", "_vary",
    )  # fmt: skip

    _app: Any
    _session: Any
    _error_views: str
    _is_shareable: bool
    _precognitive: bool
    _reason: str | None
    _request_id: str
    _cookies: dict[str, str] | None
    _form_data: Any
    _after_response: list[Any]
    _background_tasks: list[Any]
    _vary: tuple[str, ...]

    @property
    def app(self) -> App:
        """The owning :class:`karu.App` (``None`` only for bare unit-built requests)."""
        return cast("App", self._app)

    @property
    def request_id(self) -> str:
        return self._request_id

    @property
    def session(self) -> Session:
        """The visitor's session (``None`` on routes without ``StartSession()``)."""
        return cast("Session", self._session)

    @property
    def reason(self) -> str | None:
        """Machine-readable cause of a framework-guard response (see ``X-Karu-Reason``)."""
        return self._reason

    def set_reason(self, code: str) -> None:
        """Record why a guard short-circuited; the first reason wins."""
        if self._reason is None:
            self._reason = code

    @property
    def vary(self) -> tuple[str, ...]:
        """Request headers that decided what this response says."""
        return self._vary

    def add_vary(self, header: str) -> None:
        """Name ``header`` in the ``Vary`` header of whatever answers, error pages included."""
        if self.is_shareable and header.lower() == "cookie":
            return  # nobody could read one
        self._vary = (*self._vary, header)

    def same_for_everyone(self) -> None:
        """Say that the visitor and their language don't matter, as for a script or an image."""
        language = ("cookie", "accept-language")
        self._vary = tuple(h for h in self._vary if h.lower() not in language)

    @property
    def error_views(self) -> str:
        """The view namespace of the route's own error pages, or ``""``."""
        return self._error_views

    @property
    def precognitive(self) -> bool:
        return self._precognitive

    @property
    def is_shareable(self) -> bool:
        """Whether the route is ``shareable()``, so that this request doesn't say who sent it."""
        return self._is_shareable

    def attach_session(self, session: Any) -> None:
        self._session = session

    def replace_cookies(self, cookies: Mapping[str, str]) -> None:
        """Replace cached parsed cookies after EncryptCookies decrypts/drops values."""
        self._cookies = dict(cookies)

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

    async def validate[T](
        self, cls: type[T], *inline_rules: Any, bag: str = "default", final: bool = True
    ) -> T:
        """Validate request body/input against cls (two-phase Pydantic v2 + async rules).

        Pass ``final=False`` when a Precognition handler validates something else afterwards.
        """
        from karu.validation.validator import validate_request

        return await validate_request(self, cls, *inline_rules, bag=bag, final=final)

    async def validate_query[T](
        self, cls: type[T], *inline_rules: Any, bag: str = "default", final: bool = True
    ) -> T:
        """Validate only URL query parameters against cls (``final`` as in ``validate``)."""
        from karu.validation.validator import validate_request

        return await validate_request(
            self, cls, *inline_rules, bag=bag, query_only=True, final=final
        )

    async def close(self) -> None:
        """Close cached multipart form data and release temporary upload files."""
        form = self._form_data
        if form is not None:
            self._form_data = None
            await form.close()

    def pop_after_response(self) -> list[Any]:
        hooks, self._after_response = self._after_response, []
        return hooks

    def pop_background_tasks(self) -> list[Any]:
        tasks, self._background_tasks = self._background_tasks, []
        return tasks
