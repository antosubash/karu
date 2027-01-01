"""Request-scoped classic SSR Jinja2 globals registered on every ViewEngine."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time
from typing import TYPE_CHECKING, Any

from jinja2 import Undefined, pass_context
from jinja2.runtime import Context
from markupsafe import Markup

from karu._internal.errors import KaruError, ScopeError
from karu._internal.json import html_safe_json_dumps
from karu._internal.scope import current_unit
from karu.dates._tz import to_show
from karu.dates.calendar import to_datetime_local
from karu.i18n import (
    current_locale,
    format_currency,
    format_date,
    format_datetime,
    format_decimal,
    format_percent,
    format_time,
    gettext,
    ngettext,
    npgettext,
    pgettext,
    text_direction,
)
from karu.middleware.spoofing import ALLOWED_SPOOF_METHODS
from karu.session.session import current_session

if TYPE_CHECKING:
    from karu.view.engine import ViewEngine

__all__ = ["register_ssr_helpers"]


def _csrf_token() -> str:
    sess = current_session()
    if sess is not None:
        return sess.token()
    unit = current_unit()
    if unit is not None and unit.request is not None and unit.request.is_shareable:
        raise KaruError(
            "csrf_token() and csrf_field() need a session, which a shareable() route doesn't have. "
            "Move the form to a page of its own, or take shareable() off this route."
        )
    return ""


def _csrf_field() -> Markup:
    return Markup('<input type="hidden" name="_token" value="{}">').format(_csrf_token())


def _method_field(verb: str) -> Markup:
    normalized = str(verb).strip().upper()
    if normalized not in ALLOWED_SPOOF_METHODS:
        raise ValueError(
            f"Unsupported spoofed HTTP method {verb!r}; "
            f"expected one of {sorted(ALLOWED_SPOOF_METHODS)}."
        )
    return Markup('<input type="hidden" name="_method" value="{}">').format(normalized)


def _old(key: str, default: Any = "") -> Any:
    sess = current_session()
    if sess is None:
        return default
    missing = object()
    value = sess.old(key, missing)
    if value is missing:
        return default
    return "" if value is None else value  # an empty box is saved as None


def _flash(key: str, default: Any = None) -> Any:
    sess = current_session()
    if sess is None:
        return default
    return sess.get(key, default)


def _errors(bag: str = "default") -> dict[str, list[str]]:
    sess = current_session()
    if sess is None:
        return {}
    return sess.errors(bag)


def _error(key: str, bag: str = "default") -> str | None:
    msgs = _errors(bag).get(key)
    return msgs[0] if msgs else None


def _app_of(helper: str) -> Any:
    unit = current_unit()
    app = unit.app if unit is not None else None
    if app is None:
        raise ScopeError(
            f"{helper}() template helper requires an active App/UnitScope; render views "
            "inside a request or `async with app.scope(): ...`."
        )
    return app


def _route(name: str, *params: Any, **named: Any) -> str:
    return str(_app_of("route").url_for(name, *params, **named))


def _route_path(name: str, *params: Any, **named: Any) -> str:
    return str(_app_of("route_path").urls.route_path(name, *params, **named))


def _auth_user(cls: type[Any] | None = None) -> Any | None:
    from karu.auth.via import user as scope_user

    return scope_user(cls)


def _json_filter(value: Any) -> Markup:
    """``{{ data|json }}``: Karu JSON (datetimes, Decimals, models) safe in ``<script>`` and in
    single-quoted attributes (``data-props='{{ data|json }}'``); returned as Markup so autoescape
    does not mangle the quotes. Never use inside double-quoted HTML attributes."""
    # Safe in <script> and single-quoted attributes: <, >, &, ' are \u-escaped in the JSON.
    return Markup(html_safe_json_dumps(value).replace("'", "\\u0027"))  # noqa: S704


def _formatter(fn: Callable[..., str]) -> Callable[..., str]:
    # With the context Jinja can't run the filter once, at compile time, on a literal such as
    # {{ 9.99|currencyformat("EUR") }}, which would fix the first visitor's language in place.
    @pass_context
    def apply(_context: Context, value: Any, *args: Any, **kwargs: Any) -> str:
        if isinstance(value, Undefined):
            return str(value)  # a missing variable, not a value of the wrong type
        return fn(value, *args, **kwargs)

    return apply


def _strftime(value: date | time, format: str) -> str:
    """``{{ booking.starts_at|strftime("%d.%m.%Y %H:%M") }}``: a moment in ``APP_TIMEZONE``.

    It needs no Babel, and writes the same in every language.
    """
    if not isinstance(value, (date, time)):
        raise TypeError(f"strftime can't format {value!r}; check for a missing value first.")
    moment = to_show(value) if isinstance(value, datetime) else value
    return moment.strftime(format)


def _datetime_local(value: str | datetime | None) -> str:
    """``value="{{ old('starts_at', booking.starts_at)|datetime_local }}"``."""
    return to_datetime_local(value)


def register_ssr_helpers(engine: ViewEngine) -> None:
    """Register request-scoped classic SSR globals backed by active UnitScope ContextVars.

    When ``StartSession`` or an auth guard has not run (for example when ``stacks.web``
    is empty or while rendering unmatched 404/global-middleware error responses outside
    ``stacks.web``), CSRF, flash, old-input, and auth helpers return empty values / ``None``.
    """
    engine.register_function("csrf_token", _csrf_token)
    engine.register_function("csrf_field", _csrf_field)
    engine.register_function("method_field", _method_field)
    engine.register_function("old", _old)
    engine.register_function("flash", _flash)
    engine.register_function("errors", _errors)
    engine.register_function("error", _error)
    engine.register_function("route", _route)
    engine.register_function("route_path", _route_path)
    engine.register_function("auth_user", _auth_user)
    engine.register_function("_", gettext)
    engine.register_function("gettext", gettext)
    engine.register_function("ngettext", ngettext)
    engine.register_function("pgettext", pgettext)
    engine.register_function("npgettext", npgettext)
    engine.register_function("locale", current_locale)
    engine.register_function("text_direction", text_direction)
    engine.register_filter("json", _json_filter)
    engine.register_filter("strftime", _formatter(_strftime))
    engine.register_filter("datetime_local", _formatter(_datetime_local))
    engine.register_filter("dateformat", _formatter(format_date))
    engine.register_filter("datetimeformat", _formatter(format_datetime))
    engine.register_filter("timeformat", _formatter(format_time))
    engine.register_filter("decimalformat", _formatter(format_decimal))
    engine.register_filter("currencyformat", _formatter(format_currency))
    engine.register_filter("percentformat", _formatter(format_percent))
