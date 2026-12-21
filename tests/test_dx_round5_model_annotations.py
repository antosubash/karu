"""Round-5 DX: unresolvable model annotations raise an error naming the model and field."""

from __future__ import annotations

import pytest

from karu import model


def test_locally_imported_annotated_names_the_field() -> None:
    from typing import Annotated  # local import: invisible to string annotations

    with pytest.raises(TypeError) as info:

        @model.dataclass(kw_only=True, table="widgets")
        class Widget(model.Model):
            id: Annotated[int | None, model.pk()] = None

    message = str(info.value)
    assert "Widget.id" in message
    assert "module level" in message
