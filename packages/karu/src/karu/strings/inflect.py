"""Lightweight English pluralization and singularization helpers."""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = ["plural", "singular"]

_UNCOUNTABLE = frozenset(
    {
        "aircraft",
        "data",
        "deer",
        "equipment",
        "feedback",
        "fish",
        "hardware",
        "information",
        "jeans",
        "money",
        "moose",
        "news",
        "police",
        "rice",
        "series",
        "sheep",
        "software",
        "species",
        "traffic",
    }
)

_E_BEFORE_S = (
    *("ache", "avalanche", "cache", "cliche", "headache", "moustache", "niche", "quiche"),
    *(
        "auntie",
        "birdie",
        "bookie",
        "brownie",
        "calorie",
        "cookie",
        "die",
        "foodie",
        "genie",
        "goalie",
    ),
    *("genie", "goalie", "hoodie", "lie", "movie", "necktie", "newbie", "pie", "prairie", "rookie", "selfie"),
    *("smoothie", "tie", "veggie", "zombie"),
)
_ES_AFTER_O_OR_S = (
    *("echo", "embargo", "hero", "mosquito", "potato", "tomato", "torpedo", "veto"),
    *("atlas", "bias", "canvas", "census", "gas", "iris", "lens", "octopus", "surplus"),
)
_IRREGULAR_PLURALS: dict[str, str] = {
    "alias": "aliases",
    "analysis": "analyses",
    "bonus": "bonuses",
    "bus": "buses",
    "cactus": "cacti",
    "calf": "calves",
    "cache": "caches",
    "campus": "campuses",
    "child": "children",
    "crisis": "crises",
    "criterion": "criteria",
    "datum": "data",
    "diagnosis": "diagnoses",
    "focus": "foci",
    "foot": "feet",
    "fungus": "fungi",
    "goose": "geese",
    "half": "halves",
    "index": "indices",
    "knife": "knives",
    "leaf": "leaves",
    "life": "lives",
    "man": "men",
    "matrix": "matrices",
    "medium": "media",
    "mouse": "mice",
    "nucleus": "nuclei",
    "ox": "oxen",
    "person": "people",
    "phenomenon": "phenomena",
    "quiz": "quizzes",
    "self": "selves",
    "shelf": "shelves",
    "status": "statuses",
    "syllabus": "syllabi",
    "thesis": "theses",
    "tooth": "teeth",
    "vertex": "vertices",
    "virus": "viruses",
    "wife": "wives",
    "wolf": "wolves",
    "woman": "women",
    "axis": "axes",
    "corpus": "corpora",
    "hypothesis": "hypotheses",
    "loaf": "loaves",
    "parenthesis": "parentheses",
    "radius": "radii",
    "stimulus": "stimuli",
    "synopsis": "synopses",
    "thief": "thieves",
    # Regular plurals that the singular rules would cut in the wrong place.
    **{word: f"{word}s" for word in _E_BEFORE_S},
    **{word: f"{word}es" for word in _ES_AFTER_O_OR_S},
}

_IRREGULAR_SINGULARS: dict[str, str] = {
    plural_word: singular_word
    for singular_word, plural_word in _IRREGULAR_PLURALS.items()
    if plural_word not in _UNCOUNTABLE
}

_TRAILING_WORD_RE = re.compile(r"^(.*?)([A-Z]?[a-z]+|[A-Z]+)$")
_CONSONANT_Y_RE = re.compile(r"[^aeiou]y$")


def _match_case(original: str, transformed: str) -> str:
    if original.isupper():
        return transformed.upper()
    if original.istitle() or (original[:1].isupper() and original[1:].islower()):
        return transformed[:1].upper() + transformed[1:]
    return transformed


def _pluralize_word(word: str) -> str:
    low = word.lower()
    if not low or low in _UNCOUNTABLE:
        return word
    if low in _IRREGULAR_PLURALS:
        return _match_case(word, _IRREGULAR_PLURALS[low])
    if low in _IRREGULAR_SINGULARS:
        return word
    if _CONSONANT_Y_RE.search(low):
        return _match_case(word, low[:-1] + "ies")
    if low.endswith(("s", "x", "z", "ch", "sh")):
        if low.endswith("z") and not low.endswith("zz"):
            return _match_case(word, low + "zes")
        return _match_case(word, low + "es")
    return _match_case(word, low + "s")


def _singularize_word(word: str) -> str:
    low = word.lower()
    if len(low) <= 1 or low in _UNCOUNTABLE:
        return word
    if low in _IRREGULAR_SINGULARS:
        return _match_case(word, _IRREGULAR_SINGULARS[low])
    if low in _IRREGULAR_PLURALS:
        return word
    if low.endswith("ies") and len(low) > 3:
        return _match_case(word, low[:-3] + "y")
    if low.endswith(("sses", "xes", "zzes", "ches", "shes")) and len(low) > 4:
        return _match_case(word, low[:-2])
    if low.endswith("s") and not low.endswith(("ss", "us", "is")):
        return _match_case(word, low[:-1])
    return word


def _transform_last_word(value: str, fn: Callable[[str], str]) -> str:
    if not value or not value.strip():
        return value
    match = _TRAILING_WORD_RE.match(value)
    if match is None:
        return value
    prefix, word = match.groups()
    return prefix + fn(word)


def plural(value: str, count: int | None = None) -> str:
    """Return the English plural form of ``value`` (or singular when ``abs(count) == 1``)."""
    if count is not None and abs(count) == 1:
        return singular(value)
    return _transform_last_word(value, _pluralize_word)


def singular(value: str) -> str:
    """Return the English singular form of ``value``."""
    return _transform_last_word(value, _singularize_word)
