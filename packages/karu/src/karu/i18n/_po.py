"""Read, write and compile ``.po`` files with Babel, which is loaded only when one is used."""

from __future__ import annotations

import gettext
import io
import re
from pathlib import Path
from typing import TYPE_CHECKING, Final

from karu._internal.errors import KaruError

if TYPE_CHECKING:
    from babel.messages.catalog import Catalog, Message

__all__ = [
    "MessageKey",
    "TranslationFileError",
    "compile_po",
    "forms",
    "is_translated",
    "message_key",
    "message_texts",
    "new_po",
    "plural_expression",
    "read_po",
    "write_po",
]

type MessageKey = tuple[str | None, str]

_INSTALL: Final = 'Translations need Babel: install the extra with `uv add "karu[i18n]"`.'


class TranslationFileError(KaruError):
    """A translation file is missing something, broken, or can't be read."""


def message_texts(message: Message) -> tuple[str, str | None]:
    """Return the singular and the plural text that identify ``message``."""
    if isinstance(message.id, str):
        return message.id, None
    return message.id[0], message.id[1]


def message_key(message: Message) -> MessageKey:
    """Return the context and the text, which together tell messages apart in a file."""
    return message.context, message_texts(message)[0]


def forms(message: Message) -> list[str]:
    """Return the translation: one text, or one for each plural form."""
    if isinstance(message.string, str):
        return [message.string]
    return list(message.string or ())


def is_translated(message: Message) -> bool:
    """Whether every form is filled in, and nobody marked the message for review."""
    strings = forms(message)
    return bool(strings) and all(strings) and not message.fuzzy


def _known_locale(locale: str) -> str | None:
    """Return the closest name Babel has data for: ``es`` for ``es-FR``.

    Babel leaves the plural rule out of the files it writes for any other name.
    """
    from babel.core import localedata

    parts = re.split("[-_]", locale)
    names = ("_".join(parts[:end]) for end in range(len(parts), 0, -1))
    return next((name for name in names if localedata.exists(name)), None)


def new_po(locale: str) -> Catalog:
    """Return an empty catalog with the plural rule of ``locale``."""
    try:
        from babel.messages.catalog import Catalog
    except ImportError as exc:
        raise TranslationFileError(_INSTALL) from exc
    known = _known_locale(locale)
    if known is None:
        raise TranslationFileError(f"Babel has no plural rule for the language {locale!r}.")
    return Catalog(locale=known, header_comment="", fuzzy=False)


def read_po(path: Path) -> Catalog:
    """Read ``path``, or raise ``TranslationFileError`` with the line that is wrong."""
    try:
        from babel.messages import pofile
    except ImportError as exc:
        raise TranslationFileError(_INSTALL) from exc
    # The folder names the language, for files without a header.
    locale = _known_locale(path.parent.parent.name)
    try:
        content = path.read_bytes()
        catalog = pofile.read_po(io.BytesIO(content), locale=locale, abort_invalid=True)
    except pofile.PoFileError as exc:
        raise TranslationFileError(f"{path}:{exc.lineno + 1}: {exc}") from None
    except (OSError, ValueError, LookupError, IndexError) as exc:
        raise TranslationFileError(f"{path}: {exc}") from None
    if catalog.locale is None:  # The header names one that Babel doesn't know.
        catalog.locale = locale
    if b"Plural-Forms:" not in content and any(m.pluralizable for m in catalog):
        # Babel would assume the language's usual rule, and drop translations that don't fit it.
        rule = catalog.plural_forms
        raise TranslationFileError(f'{path}: add "Plural-Forms: {rule}\\n" to the header')
    return catalog


def write_po(path: Path, catalog: Catalog) -> None:
    """Write ``catalog`` to ``path``, unless the file already has the same content."""
    from babel.messages import pofile

    buffer = io.BytesIO()
    pofile.write_po(buffer, catalog, width=0)
    content = buffer.getvalue()
    if path.is_file() and path.read_bytes() == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def plural_expression(catalog: Catalog, path: Path) -> str:
    """Return the plural rule, checked here so that it can't fail while a page renders."""
    expression, count = catalog.plural_expr, catalog.num_plurals
    try:
        rule = gettext.c2py(expression)
        valid = all(0 <= rule(n) < count for n in range(200))
    except (ValueError, ZeroDivisionError) as exc:
        raise TranslationFileError(f"{path}: invalid Plural-Forms: {exc}") from None
    if not valid:
        raise TranslationFileError(f"{path}: Plural-Forms picks a form outside nplurals={count}")
    return expression


def compile_po(catalog: Catalog, path: Path) -> gettext.GNUTranslations:
    """Compile finished messages into the standard library's ``GNUTranslations``."""
    from babel.messages import mofile

    plural_expression(catalog, path)
    for message in list(catalog):
        # Babel would fill in the English text, and hide the translation of a parent language.
        if message.id and not is_translated(message):
            catalog.delete(message.id, message.context)
    buffer = io.BytesIO()
    mofile.write_mo(buffer, catalog)
    buffer.seek(0)
    return gettext.GNUTranslations(buffer)
