"""Translation functions that read the current language from the active UnitScope."""

from __future__ import annotations

import contextlib
import gettext as _stdlib
import re
from collections.abc import Generator, Mapping
from typing import TYPE_CHECKING, Any

from karu._internal.scope import (
    change_locale,
    chosen_locale,
    current_unit,
    get_attr_without_masking,
    override_locale,
    require_unit,
)
from karu.i18n._direction import TextDirection, direction_of
from karu.i18n.catalog import normalize_locale

if TYPE_CHECKING:
    from karu._internal.errors import HttpError
    from karu.i18n.catalog import Translations

__all__ = [
    "current_locale",
    "fill",
    "get_translations",
    "gettext",
    "gettext_noop",
    "ngettext",
    "npgettext",
    "pgettext",
    "placeholders",
    "preferred_locale",
    "set_locale",
    "text_direction",
    "tr",
    "translate_detail",
    "trn",
    "use_locale",
]

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_]\w*)\}")
_UNTRANSLATED = _stdlib.NullTranslations()


def fill(text: str, values: Mapping[str, Any]) -> str:
    """Replace each ``{name}`` in ``text``.

    ``str.format`` is avoided on purpose: it would let a translation read attributes of the
    values, and fail the request over a mistyped placeholder.
    """
    if not values:
        return text
    return _PLACEHOLDER_RE.sub(
        lambda m: str(values[m[1]]) if m[1] in values else m[0],
        text,
    )


def placeholders(text: str) -> set[str]:
    """Return the names that ``fill`` replaces in ``text``."""
    return set(_PLACEHOLDER_RE.findall(text))


def get_translations() -> Translations | None:
    """Return the active App's ``Translations``, or ``None`` outside a unit of work."""
    unit = current_unit()
    if unit is None or unit.app is None:
        return None
    return get_attr_without_masking(unit.app, "translations")


def _catalog(domain: str) -> _stdlib.NullTranslations:
    translations = get_translations()
    if translations is None:
        return _UNTRANSLATED
    return translations.catalog(chosen_locale() or translations.default, domain)


def _lookup(domain: str, message: str) -> str:
    # The empty message holds a file's header, which nobody wants to see.
    return _catalog(domain).gettext(message) if message else ""


def current_locale() -> str:
    """Return the current language as a tag such as ``es`` or ``pt-BR``."""
    chosen = chosen_locale()
    if chosen is not None:
        return chosen
    translations = get_translations()
    return translations.default if translations is not None else "en"


def text_direction(locale: str | None = None) -> TextDirection:
    """``"rtl"`` or ``"ltr"``: which way ``locale``, or the current language, is written."""
    return direction_of(locale or current_locale())


def set_locale(locale: str) -> None:
    """Use ``locale`` for the rest of this request, job, or command.

    Raises ``ValueError`` when the app has no such language.
    """
    unit = require_unit("set_locale")
    translations = get_translations()
    matched = translations.match(locale) if translations is not None else None
    if matched is None:
        raise ValueError(_unsupported(locale, translations))
    change_locale(unit, matched)


def _unsupported(locale: str, translations: Translations | None) -> str:
    known = ", ".join(translations.locales) if translations is not None else "none"
    text = f"Unsupported locale {locale!r} (available: {known})."
    if translations is None or not translations.enabled:
        return f"{text} This app has no locales folder configured."
    try:
        tag = normalize_locale(locale)  # also keeps a visitor's input out of the command
    except ValueError:
        return text
    return f"{text} To add it, run `i18n:extract {tag}` and restart the app."


@contextlib.contextmanager
def use_locale(locale: str | None) -> Generator[None]:
    """Switch the language inside a ``with`` block, for example to write to a recipient.

    ``None``, an empty string, or a language the app doesn't have keeps the current one, so a
    saved preference can be passed as it is.
    """
    translations = get_translations()
    matched = translations.match(locale) if translations is not None and locale else None
    if matched is None:
        yield
        return
    with override_locale(matched):
        yield


def preferred_locale(recipient: Any) -> str | None:
    """Read ``preferred_locale``, an attribute, method, or mapping key, from ``recipient``."""
    if isinstance(recipient, Mapping):
        value = recipient.get("preferred_locale")
    else:
        value = getattr(recipient, "preferred_locale", None)
    if callable(value):
        value = value()
    return value if isinstance(value, str) and value.strip() else None


def gettext(message: str, /, **values: Any) -> str:
    """Translate ``message`` into the current language, then fill in its ``{placeholders}``."""
    return fill(_lookup("messages", message), values)


def ngettext(singular: str, plural: str, n: int, /, **values: Any) -> str:
    """Translate a message that depends on a number, which is available as ``{n}``."""
    text = _catalog("messages").ngettext(singular, plural, n)
    return fill(text, {"n": n, **values})


def pgettext(context: str, message: str, /, **values: Any) -> str:
    """Translate ``message`` where ``context`` tells apart equal texts with other meanings."""
    return fill(_catalog("messages").pgettext(context, message), values)


def npgettext(context: str, singular: str, plural: str, n: int, /, **values: Any) -> str:
    """Combine ``pgettext`` and ``ngettext``."""
    text = _catalog("messages").npgettext(context, singular, plural, n)
    return fill(text, {"n": n, **values})


def gettext_noop(message: str, /) -> str:
    """Mark a constant for ``i18n:extract`` without translating it yet.

    Module-level code runs before any request, so translate where the text is used:
    ``STATUS = gettext_noop("Paid")`` and later ``gettext(STATUS)``.
    """
    return message


def tr(message: str, /, **values: Any) -> str:
    """Translate one of Karu's own messages (the ``karu`` domain)."""
    return fill(_lookup("karu", message), values)


def translate_detail(error: HttpError) -> str:
    """Translate what an HTTP error tells the visitor; the error itself stays in English."""
    if error.values and error.detail == fill(error.template, error.values):
        return tr(error.template, **error.values)
    return tr(error.detail)  # Without values, or changed by the app after it was raised.


def trn(singular: str, plural: str, n: int, /, **values: Any) -> str:
    """Translate one of Karu's own messages that depends on a number."""
    return fill(_catalog("karu").ngettext(singular, plural, n), {"n": n, **values})
