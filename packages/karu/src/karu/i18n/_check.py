"""Merge extracted messages into ``.po`` files, and check that translations are complete."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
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
    catalog_path,
    find_locales,
)

if TYPE_CHECKING:
    from babel.messages.catalog import Message as BabelMessage

__all__ = [
    "CheckReport",
    "UpdateResult",
    "check_app",
    "check_locale",
    "collect",
    "update_file",
]

_PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_]\w*)\}")
type Domains = dict[str, list[Message]]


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
    for locale in locales or find_locales(path):
        found = check_locale(path, locale, domains)
        report.problems.extend(found.problems)
        report.notes.extend(found.notes)
    return report


def collect(root: Path, views: object) -> tuple[Domains, list[str]]:
    """Return the messages of each domain, and the calls that could not be read."""
    found: Extraction = extract_app(root, views)
    domains: Domains = {FRAMEWORK_DOMAIN: framework_messages()}
    for name in (MESSAGES_DOMAIN, FRONTEND_DOMAIN):
        messages = found.messages.get(name, {}).values()
        domains[name] = sorted(messages, key=lambda m: (m.msgid, m.context or ""))
    return domains, found.problems


def update_file(
    root: Path, locale: str, domain: str, messages: Sequence[Message]
) -> UpdateResult | None:
    """Write ``messages`` to the locale's file, keeping every translation and comment.

    Messages that are no longer used move to the end as ``#~`` lines, and come back when the
    text does. Returns ``None`` when there is nothing to write.
    """
    path = catalog_path(root, locale, domain)
    exists = path.is_file()
    if not exists and not messages:
        return None
    po = read_po(path) if exists else new_po(locale)
    plural_expression(po, path)
    template = new_po(locale)
    for m in messages:
        # Without line numbers, so that moving code doesn't change every translation file.
        locations: Any = [(reference, None) for reference in m.references]
        template.add(
            m.msgid if m.plural is None else (m.msgid, m.plural),
            locations=locations,
            context=m.context,
        )
    known = {(m.context, message_texts(m)[0]) for m in po if m.id}
    wanted = {(m.context, m.msgid) for m in messages}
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
        if not any(forms(old)):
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


def check_locale(root: Path, locale: str, domains: Domains) -> CheckReport:
    """Compare the locale's files with the messages the code uses."""
    report = CheckReport()
    for domain, messages in domains.items():
        path = catalog_path(root, locale, domain)
        framework = domain == FRAMEWORK_DOMAIN
        if not path.is_file():
            if framework:
                report.notes.append(f"{locale}: Karu's own messages are not translated")
            elif messages:
                report.problems.append(f"{path}: missing; run i18n:extract {locale}")
            continue
        po = read_po(path)
        plural_expression(po, path)
        done = {(m.context, *message_texts(m)): m for m in po if m.id and is_translated(m)}
        waiting = [m.msgid for m in messages if (m.context, m.msgid, m.plural) not in done]
        if not framework:
            report.problems.extend(f"{path}: not translated: {text!r}" for text in waiting)
        elif waiting:
            report.notes.append(f"{path}: {len(waiting)} of Karu's messages stay in English")
        for message in done.values():
            where = f"{path}:{message.lineno}"
            report.problems.extend(_check_placeholders(message, where, strict=not framework))
    return report
