"""Per-App translation catalogs loaded from ``locales/<locale>/LC_MESSAGES/<domain>.po``."""

from __future__ import annotations

import copy
import gettext
import hashlib
import logging
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from karu._internal.json import encode_json_str
from karu._internal.quality import split_quality
from karu.i18n._direction import direction_of
from karu.i18n._plurals import plural_table
from karu.i18n._po import (
    TranslationFileError,
    compile_po,
    forms,
    is_translated,
    message_texts,
    plural_expression,
    read_po,
)

if TYPE_CHECKING:
    from babel.messages.catalog import Catalog

__all__ = [
    "FRAMEWORK_DOMAIN",
    "FRONTEND_DOMAIN",
    "MESSAGES_DOMAIN",
    "Translations",
    "catalog_path",
    "find_locales",
    "frontend_plurals",
    "normalize_locale",
    "parents",
]

MESSAGES_DOMAIN: Final = "messages"
FRONTEND_DOMAIN: Final = "frontend"
FRAMEWORK_DOMAIN: Final = "karu"
_DOMAINS: Final = (MESSAGES_DOMAIN, FRONTEND_DOMAIN, FRAMEWORK_DOMAIN)
_LOCALE_RE: Final = re.compile(r"[A-Za-z]{2,3}(?:[-_][A-Za-z0-9]{2,8})*")
_UNTRANSLATED: Final = gettext.NullTranslations()
_logger = logging.getLogger("karu.i18n")


def normalize_locale(raw: str) -> str:
    """Return ``raw`` as a language tag: ``pt_br`` and ``pt_BR.UTF-8`` both become ``pt-BR``."""
    text = raw.strip().partition(".")[0]
    if not _LOCALE_RE.fullmatch(text):
        raise ValueError(
            f"Invalid locale {raw!r}; expected a name such as 'es', 'pt-BR' or 'sr-Latn'."
        )
    language, *rest = re.split(r"[-_]", text)
    parts = [language.lower()]
    for part in rest:
        if len(part) == 4 and part.isalpha():
            parts.append(part.title())
        else:
            parts.append(part.upper() if len(part) <= 3 else part.lower())
    return "-".join(parts)


def parents(locale: str) -> list[str]:
    """Return ``locale`` and its less specific forms: ``zh-Hant-TW``, ``zh-Hant``, ``zh``."""
    parts = locale.split("-")
    return ["-".join(parts[:end]) for end in range(len(parts), 0, -1)]


def _chinese_script(locale: str) -> str | None:
    """Return how Chinese is written in ``locale``: browsers send the region, not the script."""
    language, *rest = locale.split("-")
    if language != "zh":
        return None
    if "Hans" in rest:
        return "Hans"
    return "Hant" if {"Hant", "TW", "HK", "MO"} & set(rest) else "Hans"


def catalog_path(root: Path, locale: str, domain: str) -> Path:
    """Return where ``domain``'s file for ``locale`` lives, reusing an existing folder."""
    folder = find_locales(root).get(locale, root / locale.replace("-", "_"))
    return folder / "LC_MESSAGES" / f"{domain}.po"


def find_locales(root: Path) -> dict[str, Path]:
    """Map each locale to its folder in ``root``; folders without translations don't count."""
    found: dict[str, Path] = {}
    if not root.is_dir():
        return found
    for folder in sorted(root.iterdir()):
        if not (folder / "LC_MESSAGES").is_dir():
            continue
        try:
            locale = normalize_locale(folder.name)
        except ValueError as exc:
            raise TranslationFileError(f"{folder}: {exc}") from None
        if locale in found:
            raise TranslationFileError(f"{folder}: same locale as {found[locale]}")
        found[locale] = folder
    return found


@dataclass(slots=True)
class _Loaded:
    locales: tuple[str, ...]
    catalogs: dict[tuple[str, str], gettext.NullTranslations] = field(default_factory=dict)
    frontend: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    signature: tuple[tuple[str, int, int], ...] = ()


class Translations:
    """The languages and messages of one App.

    ``roots`` are ``locales`` folders, most important first: the app's own, then those of its
    packages. Only the first one may hold ``frontend`` and ``karu`` messages.
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        default: str = "en",
        package_paths: Sequence[Path] = (),
        auto_reload: bool = False,
    ) -> None:
        self.path = path
        self.default = normalize_locale(default)
        self.package_paths = tuple(package_paths)
        self._auto_reload = auto_reload
        self._loaded = self._load()

    @property
    def enabled(self) -> bool:
        """Whether the app has its own ``locales`` folder configured."""
        return self.path is not None

    @property
    def locales(self) -> tuple[str, ...]:
        """The languages this App supports, starting with the default."""
        return self._loaded.locales

    def _files(self) -> list[Path]:
        roots = [r for r in (self.path, *self.package_paths) if r is not None]
        return sorted(p for root in roots for p in root.glob("*/LC_MESSAGES/*.po"))

    def _signature(self) -> tuple[tuple[str, int, int], ...]:
        try:
            stats = [(str(p), p.stat()) for p in self._files()]
        except OSError as exc:
            raise TranslationFileError(str(exc)) from None
        return tuple((name, st.st_mtime_ns, st.st_size) for name, st in stats)

    def _load(self) -> _Loaded:
        signature = self._signature()
        own = find_locales(self.path) if self.path is not None else {}
        packages = [find_locales(root) for root in self.package_paths]
        others = sorted(set(own) - {self.default})
        loaded = _Loaded(locales=(self.default, *others), signature=signature)
        problems: list[str] = []
        compiled: dict[Path, gettext.GNUTranslations] = {}
        for_browser: dict[Path, dict[str, Any]] = {}

        def compile_file(path: Path) -> gettext.GNUTranslations | None:
            if path not in compiled:
                try:
                    compiled[path] = compile_po(read_po(path), path)
                except TranslationFileError as exc:
                    problems.append(str(exc))
                    return None
            return compiled[path]

        for folder in own.values():
            for path in sorted((folder / "LC_MESSAGES").glob("*.po")):
                if path.stem not in _DOMAINS:
                    problems.append(f"{path}: unknown file; expected one of {', '.join(_DOMAINS)}")
        for locale in loaded.locales:
            names = parents(locale)
            for domain in (MESSAGES_DOMAIN, FRAMEWORK_DOMAIN):
                sources = [own, *packages] if domain == MESSAGES_DOMAIN else [own]
                paths = [
                    source[name] / "LC_MESSAGES" / f"{domain}.po"
                    for source in sources
                    for name in names
                    if name in source
                ]
                found = [c for p in paths if p.is_file() and (c := compile_file(p)) is not None]
                loaded.catalogs[locale, domain] = _chain(found)
            frontend: list[dict[str, Any]] = []
            for name in names:
                path = own[name] / "LC_MESSAGES" / f"{FRONTEND_DOMAIN}.po" if name in own else None
                if path is None or not path.is_file():
                    continue
                try:
                    if path not in for_browser:
                        for_browser[path] = _frontend_catalog(path)
                    frontend.append(for_browser[path])
                except TranslationFileError as exc:
                    problems.append(str(exc))
            loaded.frontend[locale] = _frontend_prop(locale, loaded.locales, frontend)
        if problems:
            raise TranslationFileError("\n".join(dict.fromkeys(problems)))
        return loaded

    def refresh(self) -> None:
        """Reload edited files in local development; keep the last good set on an error."""
        if not self._auto_reload:
            return
        try:
            signature = self._signature()
            if signature == self._loaded.signature:
                return
            self._loaded = self._load()
        except TranslationFileError as exc:
            _logger.warning("i18n.reload_failed: %s", exc)

    def match(self, locale: str) -> str | None:
        """Return the supported language that best fits ``locale``, or ``None``.

        ``es-MX`` matches ``es``, ``pt`` and ``pt-PT`` match ``pt-BR``, and ``zh-TW`` matches
        ``zh-Hant`` before ``zh``, which is read as simplified Chinese.
        """
        try:
            wanted = normalize_locale(locale)
        except ValueError:
            return None
        if wanted in self.locales:
            return wanted
        script = _chinese_script(wanted)
        same_script = [x for x in self.locales if script and _chinese_script(x) == script]
        for candidate in (*same_script, *parents(wanted)):
            if candidate in self.locales:
                return candidate
        language = wanted.split("-")[0]
        if script and wanted != language:
            return None  # The other way to write Chinese doesn't help this reader.
        return next((x for x in self.locales if x.split("-")[0] == language), None)

    def negotiate(self, accept_language: str) -> str | None:
        """Return the best supported language for an ``Accept-Language`` header."""
        for tag in _parse_accept_language(accept_language):
            if tag == "*":
                return self.default
            if (found := self.match(tag)) is not None:
                return found
        return None

    def catalog(self, locale: str, domain: str = MESSAGES_DOMAIN) -> gettext.NullTranslations:
        """Return the standard ``gettext`` translations for ``locale``."""
        found = self._loaded.catalogs.get((locale, domain))
        if found is None and (matched := self.match(locale)) is not None:
            found = self._loaded.catalogs.get((matched, domain))
        return found if found is not None else _UNTRANSLATED

    def frontend(self, locale: str) -> tuple[str, dict[str, Any]]:
        """Return a content-based key and the data the ``useI18n`` hook reads for ``locale``."""
        return self._loaded.frontend[self.match(locale) or self.default]


def _chain(catalogs: Iterable[gettext.GNUTranslations]) -> gettext.NullTranslations:
    """Link catalogs so a message missing from one is looked up in the next."""
    # A file can appear in several chains, and a chain is stored on its links, so copy them.
    head: gettext.NullTranslations | None = None
    for catalog in catalogs:
        link = copy.copy(catalog)
        if head is None:
            head = link
        else:
            head.add_fallback(link)
    return head if head is not None else _UNTRANSLATED


def _frontend_prop(
    locale: str, locales: Sequence[str], catalogs: list[dict[str, Any]]
) -> tuple[str, dict[str, Any]]:
    payload = {
        "locale": locale,
        "dir": direction_of(locale),
        "locales": list(locales),
        "catalogs": catalogs,
    }
    digest = hashlib.sha256(encode_json_str(payload).encode()).hexdigest()[:12]
    return f"i18n:{locale}:{digest}", payload


def frontend_plurals(po: Catalog, path: Path) -> list[int]:
    """Return the plural rule of ``po`` as the table that browsers use."""
    try:
        return plural_table(plural_expression(po, path))
    except ValueError as exc:
        raise TranslationFileError(f"{path}: {exc}") from None


def _frontend_catalog(path: Path) -> dict[str, Any]:
    po = read_po(path)
    table = frontend_plurals(po, path)
    messages: dict[str, str | list[str]] = {}
    for message in po:
        text, plural = message_texts(message)
        if text and is_translated(message):
            key = text if message.context is None else f"{message.context}\x04{text}"
            strings = forms(message)
            messages[key] = strings[0] if plural is None else strings
    return {"messages": messages, "plural": table}


def _parse_accept_language(header: str) -> list[str]:
    """Return the header's language tags, most preferred first, without those at ``q=0``."""
    items = [split_quality(item) for item in header.split(",")[:32]]
    accepted = [(quality, tag) for tag, quality, _ in items if tag and quality > 0]
    accepted.sort(key=lambda pair: pair[0], reverse=True)
    return [tag for _, tag in accepted]
