"""Merge extracted messages into ``.po`` files, and check that translations are complete."""

from __future__ import annotations

import re
from collections.abc import Container, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from karu._internal.fs import resolve_app_root
from karu.i18n._extract import Extraction, Message, extract_app
from karu.i18n._framework import framework_messages
from karu.i18n._po import (
    forms,
    is_translated,
    message_texts,
    new_po,
    plural_expression,
    read_po,
    write_po,
)
from karu.i18n.catalog import (
    FRAMEWORK_DOMAIN,
    FRONTEND_DOMAIN,
    MESSAGES_DOMAIN,
    Translations,
    catalog_path,
    find_locales,
    frontend_plurals,
    normalize_locale,
    parents,
)

if TYPE_CHECKING:
    from babel.messages.catalog import Catalog
    from babel.messages.catalog import Message as BabelMessage

__all__ = [
    "CheckReport",
    "UpdateResult",
    "check_app",
    "check_locale",
    "collect",
    "package_texts",
    "update_file",
]

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_]\w*)\}")
type Domains = dict[str, list[Message]]
type Identity = tuple[str | None, str, str | None]


@dataclass(slots=True)
class UpdateResult:
    path: Path
    total: int
    added: int
    obsolete: int
    untranslated: int


@dataclass(slots=True)
class CheckReport:
    """Problems that should fail a build, and notes that should not."""

    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def check_app(app: Any, locales: Sequence[str] | None = None) -> CheckReport:
    """Check ``locales``, or every language in the app's ``locales_path``."""
    path = app.translations.path
    if path is None:
        raise ValueError(
            "Set Options(locales_path=...) to the folder that holds your translations."
        )
    domains, problems = collect(resolve_app_root(app), app.views)
    report = CheckReport(problems)
    found_locales = find_locales(path)
    default = app.translations.default
    if not found_locales:
        report.notes.append(f"{path}: no translations yet")
    if not (_is_english(default) or found_locales.keys() & set(parents(default))):
        report.problems.append(f"APP_LOCALE is {default!r}, but {path} has no such language")
    for locale in map(normalize_locale, locales or found_locales):
        found = check_locale(path, locale, domains)
        report.problems.extend(found.problems)
        report.notes.extend(found.notes)
    return report


def _is_english(locale: str) -> bool:
    return locale.split("-")[0] == "en"


def package_texts(translations: Translations) -> set[tuple[str | None, str]]:
    """Return the messages of the app's packages, which the app's own file may override."""
    paths = [
        path
        for root in translations.package_paths
        for path in root.glob(f"*/LC_MESSAGES/{MESSAGES_DOMAIN}.po")
    ]
    return {(m.context, message_texts(m)[0]) for path in paths for m in read_po(path) if m.id}


def collect(root: Path, views: object) -> tuple[Domains, list[str]]:
    """Return the messages of each domain, and the calls that could not be read."""
    found: Extraction = extract_app(root, views)
    domains: Domains = {FRAMEWORK_DOMAIN: framework_messages()}
    for name in (MESSAGES_DOMAIN, FRONTEND_DOMAIN):
        messages = found.messages.get(name, {}).values()
        domains[name] = sorted(messages, key=lambda m: (m.msgid, m.context or ""))
    return domains, found.problems


def update_file(
    root: Path,
    locale: str,
    domain: str,
    messages: Sequence[Message],
    *,
    keep: Container[tuple[str | None, str]] = (),
) -> UpdateResult | None:
    """Write ``messages`` to the locale's file, keeping every translation and comment.

    Messages that are no longer used move to the end as ``#~`` lines, and come back when the
    text does, except those in ``keep``. Returns ``None`` when there is nothing to write.
    """
    path = catalog_path(root, locale, domain)
    exists = path.is_file()
    if not exists and not messages:
        return None
    po = read_po(path) if exists else new_po(locale)
    if domain == FRONTEND_DOMAIN:
        frontend_plurals(po, path)
    else:
        plural_expression(po, path)
    template = new_po(locale)
    wanted = {(m.context, m.msgid) for m in messages}
    for m in messages:
        # Without line numbers, so that moving code doesn't change every translation file.
        locations: Any = [(reference, None) for reference in m.references]
        template.add(
            m.msgid if m.plural is None else (m.msgid, m.plural),
            locations=locations,
            context=m.context,
        )
    for old in po:
        identity = (old.context, message_texts(old)[0])
        if old.id and identity in keep and identity not in wanted:
            template.add(old.id, context=old.context)
    known = {(m.context, message_texts(m)[0]) for m in po if m.id}
    for key, old in list(po.obsolete.items()):
        identity = (old.context, message_texts(old)[0])
        if identity in wanted and identity not in known:
            po[old.id] = old
        if identity in wanted:
            del po.obsolete[key]
    # Fuzzy matching would guess translations from texts that only look alike.
    po.update(template, no_fuzzy_matching=True, update_creation_date=False)
    for key, old in list(po.obsolete.items()):
        old.locations = []
        if old.fuzzy or not any(forms(old)):  # an unused entry can't keep its fuzzy mark
            del po.obsolete[key]
    write_po(path, po)
    untranslated = sum(1 for m in po if m.id and not is_translated(m))
    return UpdateResult(path, len(wanted), len(wanted - known), len(po.obsolete), untranslated)


def _placeholders(texts: Iterable[str | None]) -> set[str]:
    return {name for text in texts if text for name in _PLACEHOLDER_RE.findall(text)}


def _names(placeholders: Iterable[str]) -> str:
    return ", ".join(f"{{{name}}}" for name in sorted(placeholders))


def _check_placeholders(message: BabelMessage, where: str, *, strict: bool) -> list[str]:
    text, plural = message_texts(message)
    expected = _placeholders((text, plural))
    # A form for one number may spell it out, so {n} can be left out of a plural.
    needed = expected - {"n"} if plural is not None else expected
    problems: list[str] = []
    for string in forms(message):
        used = _placeholders((string,))
        if unknown := used - expected:
            problems.append(f"{where}: {text!r}: unknown placeholder {_names(unknown)}")
        if strict and (missing := needed - used):
            problems.append(f"{where}: {text!r}: missing placeholder {_names(missing)}")
    return problems


def _translations(po: Catalog) -> dict[Identity, BabelMessage]:
    return {(m.context, *message_texts(m)): m for m in po if m.id and is_translated(m)}


def _parent_translations(root: Path, locale: str, domain: str) -> set[Identity]:
    """Return what ``locale`` inherits, such as the messages of ``es`` for ``es-MX``."""
    folders = find_locales(root)
    paths = [
        catalog_path(root, parent, domain) for parent in parents(locale)[1:] if parent in folders
    ]
    return {key for path in paths if path.is_file() for key in _translations(read_po(path))}


def check_locale(root: Path, locale: str, domains: Domains) -> CheckReport:
    """Compare the locale's files with the messages the code uses."""
    report = CheckReport()
    for domain, messages in domains.items():
        path = catalog_path(root, locale, domain)
        framework = domain == FRAMEWORK_DOMAIN
        inherited = _parent_translations(root, locale, domain)
        # The text in the code is English, so English needs no translation.
        messages = [] if _is_english(locale) else messages
        messages = [m for m in messages if (m.context, m.msgid, m.plural) not in inherited]
        if not path.is_file():
            if framework and messages:
                report.notes.append(f"{locale}: Karu's own messages are not translated")
            elif messages:
                report.problems.append(f"{path}: missing; run i18n:extract {locale}")
            continue
        po = read_po(path)
        plural_expression(po, path)
        done = _translations(po)
        waiting = [m.msgid for m in messages if (m.context, m.msgid, m.plural) not in done]
        if not framework:
            report.problems.extend(f"{path}: not translated: {text!r}" for text in waiting)
        elif waiting:
            report.notes.append(f"{path}: {len(waiting)} of Karu's messages stay in English")
        for message in done.values():
            where = f"{path}:{message.lineno}"
            report.problems.extend(_check_placeholders(message, where, strict=not framework))
    return report
