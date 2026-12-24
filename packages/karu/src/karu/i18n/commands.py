"""Console commands that keep translation files complete."""

from __future__ import annotations

from karu._internal.errors import KaruError
from karu._internal.fs import resolve_app_root
from karu.console._args import positional_args
from karu.console.command import ConsoleContext
from karu.i18n._check import (
    check_app,
    choose_locales,
    collect,
    locales_root,
    package_texts,
    update_file,
)
from karu.i18n.catalog import MESSAGES_DOMAIN

__all__ = ["I18nCheckCommand", "I18nExtractCommand"]


class I18nExtractCommand:
    """Find text to translate and update each language's files."""

    name = "i18n:extract"
    with_startup_hooks = False
    description = "Find text to translate and update the .po files."
    usage = "i18n:extract [locales...]"

    async def handle(self, c: ConsoleContext) -> int:
        try:
            root = locales_root(c.app)
            locales = choose_locales(root, positional_args(c.args))
            if not locales:
                c.error("Name a language to add, such as: i18n:extract es")
                return 1
            domains, scan = collect(resolve_app_root(c.app), c.app.views)
            if scan.unreadable:
                # The text in these files would look unused, and lose its translations.
                for problem in scan.unreadable:
                    c.error(problem)
                c.error("Nothing was updated: fix these files first.")
                return 1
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
        for problem in scan.problems:
            c.warning(problem)
        return 0


class I18nCheckCommand:
    """Fail when a translation is missing or broken; made for CI."""

    name = "i18n:check"
    with_startup_hooks = False
    description = "Check that every translation is complete and valid."
    usage = "i18n:check [locales...]"

    async def handle(self, c: ConsoleContext) -> int:
        try:
            report = check_app(c.app, positional_args(c.args))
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
        c.info(f"Translations are complete: {', '.join(report.locales) or 'no languages yet'}.")
        return 0
