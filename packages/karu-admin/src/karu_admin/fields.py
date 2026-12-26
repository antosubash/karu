"""One column of a model, as the panel lists, shows and edits it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from sqlalchemy.orm import InstrumentedAttribute

if TYPE_CHECKING:
    from karu_admin.tenant_names import TenantName

__all__ = ["Field", "plain_type"]


@dataclass(frozen=True, slots=True)
class Field:
    """A column of a model that may be shown."""

    name: str
    label: str
    column: InstrumentedAttribute[Any]
    sortable: bool
    points_to: str | None = None
    """The name of the section whose records this column refers to."""
    choices: tuple[tuple[Any, str], ...] = ()
    """Allowed values and their labels when restricted by ``Resource(choices=...)``."""
    named_by: TenantName | None = None
    """How to name what this column refers to, if no section does."""

    def choice_label(self, value: Any) -> str | None:  # noqa: ANN401 - whatever a column holds
        """Return the configured label for ``value``, or None if none matches."""
        for choice, label in self.choices:
            if isinstance(choice, bool) is isinstance(value, bool) and choice == value:
                return label
        return None


def plain_type(column: InstrumentedAttribute[Any]) -> Any:  # noqa: ANN401 - SQLAlchemy's types
    """Return SQLAlchemy's own type of a column, below the one that an app or Karu made of it."""
    kind = column.type
    return kind.impl_instance if isinstance(kind, sa.TypeDecorator) else kind
