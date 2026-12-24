"""Console commands that keep translation files complete."""

from __future__ import annotations

from pathlib import Path

from karu._internal.errors import KaruError
from karu._internal.fs import resolve_app_root
from karu.console._args import positional_args
from karu.console.command import ConsoleContext
from karu.i18n._check import check_app, collect, package_texts, update_file
from karu.i18n.catalog import MESSAGES_DOMAIN, Translations, find_locales, normalize_locale

__all__ = ["I18nCheckCommand", "I18nExtractCommand"]


def _locales_path(c: ConsoleContext) -> Path | None:
    translations = c.app.translations if c.app is not None else None
    if not isinstance(translations, Translations) or translations.path is None:
        c.error("Set Options(locales_path=...) to the folder that holds your translations.")
        return None
    return translations.path


def _choose_locales(c: ConsoleContext, root: Path) -> list[str]:
    names = positional_args(c.args)
    if names:
        return list(dict.fromkeys(normalize_locale(name) for name in names))
    return list(find_locales(root))


class I18nExtractCommand:
    """Find text to translate and update each language's files."""

    name = "i18n:extract"
    with_startup_hooks = False
    description = "Find text to translate and update the .po files."
    usage = "i18n:extract [locales...]"

    async def handle(self, c: ConsoleContext) -> int:
        root = _locales_path(c)
        if root is None:
            return 1
        try:
            locales = _choose_locales(c, root)
            if not locales:
                c.error("Name a language to add, such as: i18n:extract es")
                return 1
            domains, problems = collect(resolve_app_root(c.app), c.app.views)
            overrides = package_texts(c.app.translations)
            for locale in locales:
                for domain, messages in domains.items():
                    keep = overrides if domain == MESSAGES_DOMAIN else ()
                    result = update_file(root, locale, domain, messages, keep=keep)
                    if result is not None:
                        c.info(
                            f"{result.path}: {result.total} messages, {result.added} new, "
                            f"{result.untranslated} to translate, {result.obsolete} unused"
                        )
        except (KaruError, ValueError) as exc:
            c.error(str(exc))
            return 1
        for problem in problems:
            c.warning(problem)
        return 0


class I18nCheckCommand:
    """Fail when a translation is missing or broken; made for CI."""

    name = "i18n:check"
    with_startup_hooks = False
    description = "Check that every translation is complete and valid."
    usage = "i18n:check [locales...]"

    async def handle(self, c: ConsoleContext) -> int:
        root = _locales_path(c)
        if root is None:
            return 1
        try:
            locales = _choose_locales(c, root)
            report = check_app(c.app, locales)
        except (KaruError, ValueError) as exc:
            c.error(str(exc))
            return 1
        for note in report.notes:
            c.info(note)
        for problem in report.problems:
            c.error(problem)
        if report.problems:
            c.error(f"{len(report.problems)} problem(s) found.")
            return 1
        c.info(f"Translations are complete: {', '.join(locales) or 'no languages yet'}.")
        return 0
