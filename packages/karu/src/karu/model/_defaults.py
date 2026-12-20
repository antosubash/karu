"""Dataclass default filling for Mapping-based inserts."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Any

from karu.model.meta import ModelSpec

__all__ = ["fill_dataclass_defaults"]


def fill_dataclass_defaults(
    raw: dict[str, Any], spec: ModelSpec, resolve_key: Callable[[str, ModelSpec], str | None]
) -> None:
    """Add declared dataclass defaults for fields omitted from a Mapping insert.

    Mirrors passing a model instance (and Eloquent's ``$attributes``): omitted fields take their
    ``default`` / ``default_factory``. Keys are matched by field name or column name; primary
    keys and managed timestamps are left to the insert pipeline.
    """
    supplied = {resolve_key(k, spec) for k in raw}
    skip = {spec.pk_field, spec.created_at_field, spec.updated_at_field}
    for dc_field in dataclasses.fields(spec.model_cls):
        name = dc_field.name
        if name in supplied or name in skip or name not in spec.field_to_column:
            continue
        if dc_field.default is not dataclasses.MISSING:
            value = dc_field.default
        elif dc_field.default_factory is not dataclasses.MISSING:
            value = dc_field.default_factory()
        else:
            continue
        raw[name] = value
