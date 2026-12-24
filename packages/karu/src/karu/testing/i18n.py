"""Assertion that an app's translations are complete."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karu.app import App

__all__ = ["assert_translations_complete"]


def assert_translations_complete(app: App, *locales: str) -> None:
    """Fail when text in the app has no translation, or a translation is broken.

    This is ``i18n:check`` as a test. It checks every language unless ``locales`` names some.
    """
    from karu.i18n._check import check_app  # Loads Jinja, which many apps never use.

    problems = check_app(app, locales).problems
    if problems:
        raise AssertionError("Translations are incomplete:\n" + "\n".join(problems))
