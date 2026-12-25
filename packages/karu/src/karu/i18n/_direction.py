"""Which way a language is written."""

from __future__ import annotations

from typing import Literal

__all__ = ["TextDirection", "direction_of"]

type TextDirection = Literal["ltr", "rtl"]

_RTL_LANGUAGES = frozenset(
    {"ar", "arc", "ckb", "dv", "fa", "he", "iw", "nqo", "ps", "sd", "syr", "ug", "ur", "yi"}
)
_RTL_SCRIPTS = frozenset({"adlm", "arab", "hebr", "nkoo", "rohg", "syrc", "thaa"})


def direction_of(locale: str) -> TextDirection:
    """``"rtl"`` or ``"ltr"`` for the language tag ``locale``.

    A script in the tag decides, as in ``pa_Arab`` or ``az-Latn``; otherwise the language.
    """
    language, *rest = locale.replace("-", "_").lower().split("_")
    script = next((part for part in rest if len(part) == 4), None)
    if script is not None:
        return "rtl" if script in _RTL_SCRIPTS else "ltr"
    return "rtl" if language in _RTL_LANGUAGES else "ltr"
