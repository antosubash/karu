"""Console commands that keep translation files complete."""

from __future__ import annotations

import click

from karu._internal.errors import KaruError
from karu._internal.fs import resolve_app_root
from karu.console.command import ConsoleContext
from karu.i18n._check import (
    check_app,
    choose_locales,
    collect,
    is_english,
    locales_root,
    package_gaps,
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
    params = (
        click.Argument(["locales"], nargs=-1),
        click.Option(
            ["--with-framework"],
            is_flag=True,
            default=False,
            help="Also generate or update karu.po with Karu's own framework messages.",
        ),
        click.Option(
            ["--with-packages"],
            is_flag=True,
            default=False,
            help="Also include untranslated messages from installed packages in messages.po.",
        ),
    )

    async def handle(self, c: ConsoleContext) -> int:
        try:
            root = locales_root(c.app)
            locales = choose_locales(root, c.params["locales"])
            if not locales:
                c.error("Name a language to add, such as: i18n:extract es")
                return 1
            domains, scan = collect(
                resolve_app_root(c.app),
                c.app.views,
                with_framework=bool(c.params["with_framework"]),
            )
            if scan.unreadable:
                # The text in these files would look unused, and lose its translations.
                for problem in scan.unreadable:
                    c.error(problem)
                c.error("Nothing was updated: fix these files first.")
                return 1
            with_packages = bool(c.params["with_packages"])
            overrides = package_texts(c.app.translations)
            for locale in locales:
                english = is_english(locale)
                for domain, found in domains.items():
                    messages, keep = found, ()
                    if domain == MESSAGES_DOMAIN:
                        keep = overrides
                        if with_packages and not english:
                            wanted = {(m.context, m.msgid) for m in found}
                            gaps = package_gaps(c.app.translations, locale)
                            messages = [
                                *found,
                                *(m for m in gaps if (m.context, m.msgid) not in wanted),
                            ]
                    result = update_file(root, locale, domain, messages, keep=keep)
                    if result is not None:
                        if english:
                            c.info(
                                f"{result.path}: {result.total} messages, {result.added} new, "
                                f"{result.obsolete} unused (source language; no translation needed)"
                            )
                        else:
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
    params = (click.Argument(["locales"], nargs=-1),)

    async def handle(self, c: ConsoleContext) -> int:
        try:
            report = check_app(c.app, c.params["locales"])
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
