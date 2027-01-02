"""Merge extracted messages into ``.po`` files, and check that translations are complete."""

from __future__ import annotations

from collections.abc import Container, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from karu._internal.fs import resolve_app_root
from karu.i18n._extract import Extraction, Message, extract_app
from karu.i18n._framework import framework_messages
from karu.i18n._po import (
    MessageKey,
    forms,
    is_translated,
    message_key,
    message_texts,
    new_po,
    plural_expression,
    read_po,
    write_po,
)
from karu.i18n._translate import placeholders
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
    "choose_locales",
    "collect",
    "is_english",
    "locales_root",
    "package_gaps",
    "package_texts",
    "update_file",
]

type Domains = dict[str, Sequence[Message]]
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
    locales: list[str] = field(default_factory=list)


def locales_root(app: Any) -> Path:
    """Return the app's ``locales`` folder, or raise ``ValueError`` when it has none."""
    path = app.translations.path if app is not None else None
    if path is None:
        raise ValueError(
            "Set Options(locales_path=...) to the folder that holds your translations."
        )
    return path


def choose_locales(root: Path, names: Iterable[str]) -> list[str]:
    """Return the languages in ``names``, or every one that has a folder in ``root``."""
    return list(dict.fromkeys(map(normalize_locale, names))) or list(find_locales(root))


def check_app(app: Any, names: Iterable[str] = ()) -> CheckReport:
    """Check the languages in ``names``, or every one in the app's ``locales_path``."""
    root = locales_root(app)
    domains, scan = collect(resolve_app_root(app), app.views)
    report = CheckReport([*scan.unreadable, *scan.problems], locales=choose_locales(root, names))
    default = app.translations.default
    if not is_english(default) and find_locales(root).keys().isdisjoint(parents(default)):
        report.problems.append(f"APP_LOCALE is {default!r}, but {root} has no such language")
    for locale in report.locales:
        found = check_locale(root, locale, domains, translations=app.translations)
        report.problems.extend(found.problems)
        report.notes.extend(found.notes)
    return report


def is_english(locale: str) -> bool:
    return locale.split("-")[0] == "en"


def package_texts(translations: Translations) -> set[MessageKey]:
    """Return the messages of the app's packages, which the app's own file may override."""
    paths = [
        path
        for root in translations.package_paths
        for path in root.glob(f"*/LC_MESSAGES/{MESSAGES_DOMAIN}.po")
    ]
    return {message_key(m) for path in paths for m in read_po(path) if m.id}


def package_gaps(translations: Translations, locale: str) -> list[Message]:
    """Return the messages that no installed package translates into ``locale``.

    The app's own file is where to translate them, so ``i18n:extract`` lists them there.
    """
    own = set(parents(locale))
    found: dict[MessageKey, Message] = {}
    translated: set[MessageKey] = set()
    for root in translations.package_paths:
        for tag, folder in find_locales(root).items():
            path = folder / "LC_MESSAGES" / f"{MESSAGES_DOMAIN}.po"
            if not path.is_file():
                continue
            for m in read_po(path):
                if not m.id:
                    continue
                key = message_key(m)
                plural = m.id[1] if isinstance(m.id, (list, tuple)) else None
                found.setdefault(key, Message(key[1], plural, key[0]))
                if tag in own and is_translated(m):
                    translated.add(key)
    return [message for key, message in sorted(found.items(), key=str) if key not in translated]


def collect(
    root: Path, views: object, *, with_framework: bool = True
) -> tuple[Domains, Extraction]:
    """Return the messages of each domain, and what the scan reported."""
    found = extract_app(root, views)
    domains: Domains = {}
    # The frontend comes first: a language it can't show is refused before any file is written.
    for name in (FRONTEND_DOMAIN, MESSAGES_DOMAIN):
        messages = found.messages.get(name, {}).values()
        domains[name] = sorted(messages, key=lambda m: (m.msgid, m.context or ""))
    if with_framework:
        domains[FRAMEWORK_DOMAIN] = framework_messages()
    return domains, found


def _template(locale: str, messages: Iterable[Message]) -> Catalog:
    """Return ``messages`` as a file without translations, for Babel to merge."""
    template = new_po(locale)
    for m in messages:
        # Without line numbers, so that moving code doesn't change every translation file.
        locations: Any = [(reference, None) for reference in m.references]
        template.add(
            m.msgid if m.plural is None else (m.msgid, m.plural),
            locations=locations,
            context=m.context,
        )
    return template


def _revive(po: Catalog, wanted: Container[MessageKey], known: Container[MessageKey]) -> None:
    """Bring back unused translations whose text is in the code again."""
    for key, old in list(po.obsolete.items()):
        if message_key(old) in wanted:
            if message_key(old) not in known:
                po[old.id] = old
            del po.obsolete[key]


def update_file(
    root: Path,
    locale: str,
    domain: str,
    messages: Sequence[Message],
    *,
    keep: Container[MessageKey] = (),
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
    wanted = {(m.context, m.msgid) for m in messages}
    known = {message_key(m) for m in po if m.id}
    template = _template(locale, messages)
    for old in po:
        if old.id and message_key(old) in keep and message_key(old) not in wanted:
            template.add(old.id, context=old.context)
    _revive(po, wanted, known)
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
    return {name for text in texts if text for name in placeholders(text)}


def _names(names: Iterable[str]) -> str:
    return ", ".join(f"{{{name}}}" for name in sorted(names))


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


def check_locale(
    root: Path,
    locale: str,
    domains: Domains,
    *,
    translations: Translations | None = None,
) -> CheckReport:
    """Compare the locale's files with the messages the code uses."""
    report = CheckReport()
    for domain, messages in domains.items():
        path = catalog_path(root, locale, domain)
        framework = domain == FRAMEWORK_DOMAIN
        inherited = _parent_translations(root, locale, domain)
        # The text in the code is English, so English needs no translation.
        messages = [] if is_english(locale) else messages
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
    if translations is not None and not is_english(locale):
        gaps = package_gaps(translations, locale)
        if gaps:
            path = catalog_path(root, locale, MESSAGES_DOMAIN)
            inherited = _parent_translations(root, locale, MESSAGES_DOMAIN)
            app_identities = {
                (m.context, m.msgid, m.plural) for m in domains.get(MESSAGES_DOMAIN, ())
            }
            po = read_po(path) if path.is_file() else None
            done = _translations(po) if po is not None else {}
            present = {message_key(m) for m in po if m.id} if po is not None else set()
            unlisted = 0
            for m in gaps:
                identity = (m.context, m.msgid, m.plural)
                if identity in inherited or identity in done or identity in app_identities:
                    continue
                if (m.context, m.msgid) in present:
                    report.problems.append(f"{path}: not translated: {m.msgid!r}")
                else:
                    unlisted += 1
            if unlisted:
                noun = "message stays" if unlisted == 1 else "messages stay"
                report.notes.append(
                    f"{locale}: {unlisted} package {noun} in English "
                    f"(run i18n:extract --with-packages {locale} to include)"
                )
    return report
