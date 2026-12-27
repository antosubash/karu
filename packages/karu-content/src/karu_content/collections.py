"""Typed content collections and custom field validation for ``karu-content``."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from karu.i18n import gettext as _
from karu.i18n import gettext_noop
from karu_pages.blocks import safe_url

type FieldKind = Literal["text", "textarea", "url", "select", "number", "checkbox"]
type BodyFormat = Literal["markdown", "blocks"]

_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FIELD_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True, slots=True)
class Field:
    """One typed custom metadata field on a ``Collection``.

    ``label``, ``placeholder`` and the labels of ``options`` are translated where they are
    shown: mark them with ``gettext_noop()`` so ``i18n:extract`` finds them.
    """

    name: str
    label: str
    kind: FieldKind = "text"
    required: bool = False
    default: Any = ""
    options: tuple[tuple[str, str], ...] = ()
    placeholder: str = ""
    show_in_card: bool = True

    def validate_definition(self, collection_slug: str, problems: list[Exception]) -> None:
        if not _FIELD_NAME_RE.fullmatch(self.name):
            problems.append(
                ValueError(
                    f"Collection {collection_slug!r} field name {self.name!r} must be snake_case."
                )
            )
        if self.kind not in ("text", "textarea", "url", "select", "number", "checkbox"):
            problems.append(
                ValueError(
                    f"Collection {collection_slug!r} field {self.name!r} has unknown kind "
                    f"{self.kind!r}."
                )
            )
        if self.kind == "select" and not self.options:
            problems.append(
                ValueError(
                    f"Collection {collection_slug!r} select field {self.name!r} needs options."
                )
            )


@dataclass(frozen=True, slots=True)
class Collection:
    """A typed content collection (such as ``articles``, ``news``, or ``assets``).

    ``label``, ``singular`` and ``description`` are translated where they are shown: mark them
    with ``gettext_noop()`` so ``i18n:extract`` finds them.
    """

    slug: str
    label: str
    singular: str = ""
    path: str | None = None
    description: str = ""
    fields: tuple[Field, ...] = ()
    default_format: BodyFormat = "markdown"
    feeds: bool = True
    per_page: int | None = None
    show_author: bool = True
    """Name the editor on public pages and feeds. Turn it off when a field holds the byline."""

    @property
    def resolved_path(self) -> str:
        raw = self.path if self.path is not None else f"/{self.slug}"
        return "/" + raw.strip().strip("/")

    @property
    def singular_label(self) -> str:
        """What one item is called, as in “New Article”: ``singular``, or ``<label> entry``."""
        if self.singular:
            return _(self.singular)
        return _("{label} entry").format(label=_(self.label))

    def validate_definition(self, problems: list[Exception]) -> None:
        if not _SLUG_RE.fullmatch(self.slug):
            problems.append(
                ValueError(
                    f"Collection slug {self.slug!r} must be lowercase letters, digits, and hyphens."
                )
            )
        if self.resolved_path == "/":
            problems.append(ValueError(f"Collection {self.slug!r} path must be a non-root prefix."))
        if self.default_format not in ("markdown", "blocks"):
            problems.append(
                ValueError(
                    f"Collection {self.slug!r} default_format must be 'markdown' or 'blocks'."
                )
            )
        if self.per_page is not None and (self.per_page < 1 or self.per_page > 100):
            problems.append(
                ValueError(f"Collection {self.slug!r} per_page must be between 1 and 100.")
            )
        seen: set[str] = set()
        for f in self.fields:
            if f.name in seen:
                problems.append(
                    ValueError(f"Collection {self.slug!r} has duplicate field {f.name!r}.")
                )
            seen.add(f.name)
            f.validate_definition(self.slug, problems)


def default_collections() -> tuple[Collection, ...]:
    """Return the built-in collections used when an app passes no ``collections`` option."""
    return (
        Collection(
            slug="articles",
            label=gettext_noop("Articles"),
            singular=gettext_noop("Article"),
            path="/articles",
        ),
        Collection(
            slug="news",
            label=gettext_noop("News"),
            singular=gettext_noop("News item"),
            path="/news",
        ),
    )


def cover_image_url(raw: object) -> str:
    """Return ``raw`` if it is a safe URL that fits its column, or ``""``."""
    checked = safe_url(str(raw or "")) or ""
    return checked if len(checked) <= 500 else ""


def validate_custom_fields(
    collection: Collection,
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Validate and coerce ``raw`` custom field inputs against ``collection.fields``."""
    cleaned: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for spec in collection.fields:
        val = raw.get(spec.name)
        if spec.kind == "checkbox":
            if isinstance(val, bool):
                cleaned[spec.name] = val
            else:
                cleaned[spec.name] = str(val or "").strip().lower() in ("1", "true", "on", "yes")
            continue

        text = "" if val is None else str(val).strip()
        if not text:
            if spec.required:
                errors[f"field_{spec.name}"] = _("{label} is required.").format(label=_(spec.label))
            else:
                cleaned[spec.name] = spec.default if spec.default not in (None, "") else ""
            continue

        if spec.kind == "url":
            checked = safe_url(text)
            if not checked:
                errors[f"field_{spec.name}"] = _("{label} must be a valid URL.").format(
                    label=_(spec.label)
                )
            else:
                cleaned[spec.name] = checked
        elif spec.kind == "number":
            try:
                num = float(text)
            except ValueError:
                num = math.nan
            if not math.isfinite(num):  # JSON has no such numbers
                errors[f"field_{spec.name}"] = _("{label} must be a number.").format(
                    label=_(spec.label)
                )
            else:
                cleaned[spec.name] = int(num) if num.is_integer() else num
        elif spec.kind == "select":
            allowed = {opt_val for opt_val, _opt_label in spec.options}
            if text not in allowed:
                errors[f"field_{spec.name}"] = _("{label} has an invalid choice.").format(
                    label=_(spec.label)
                )
            else:
                cleaned[spec.name] = text
        else:
            cleaned[spec.name] = text
    return cleaned, errors
