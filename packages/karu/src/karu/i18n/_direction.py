"""Which way a language is written."""

from __future__ import annotations

from itertools import takewhile
from typing import Literal

__all__ = ["TextDirection", "direction_of"]

type TextDirection = Literal["ltr", "rtl"]

_RTL_LANGUAGES = frozenset(
    {
        "ar",
        "arc",
        "azb",
        "ckb",
        "dv",
        "fa",
        "he",
        "iw",
        "ks",
        "nqo",
        "pnb",
        "ps",
        "sd",
        "syr",
        "ug",
        "ur",
        "yi",
    }
)
# Languages that are written from the right only in these countries.
_RTL_REGIONS = frozenset({("az", "ir"), ("pa", "pk")})
_RTL_SCRIPTS = frozenset({"adlm", "arab", "hebr", "nkoo", "rohg", "syrc", "thaa"})


def direction_of(locale: str) -> TextDirection:
    """``"rtl"`` or ``"ltr"`` for the language tag ``locale``.

    A script in the tag decides, as in ``pa_Arab`` or ``az-Latn``; otherwise the language.
    """
    tag, _, modifier = locale.replace("-", "_").lower().partition("@")
    if modifier in ("devanagari", "latin"):  # how POSIX names a script, as in "ks_IN@latin"
        return "ltr"
    tag = tag.split(".")[0]
    language, *rest = tag.split("_")
    # A one-letter subtag starts an extension, such as "u-nu-latn": no script or region there.
    rest = list(takewhile(lambda part: len(part) > 1, rest))
    script = next((part for part in rest if len(part) == 4), None)
    if script is not None:
        return "rtl" if script in _RTL_SCRIPTS else "ltr"
    rtl = language in _RTL_LANGUAGES or any((language, part) in _RTL_REGIONS for part in rest)
    return "rtl" if rtl else "ltr"
