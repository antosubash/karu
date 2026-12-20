"""Lazy relation-target resolution: forward refs, self refs and ``TYPE_CHECKING`` imports."""

from __future__ import annotations

import inspect
import sys
from typing import Any, get_type_hints

from karu.model._columns import _extract_target_type
from karu.model._helpers import unwrap_annotated

__all__ = ["resolve_relation_target"]


def _find_model_by_name(owner_cls: type[Any], name: str) -> type[Any] | None:
    """Find a Karu model class called ``name`` among loaded modules (owner's package first)."""
    package = str(getattr(owner_cls, "__module__", "")).rpartition(".")[0]
    found: dict[int, type[Any]] = {}
    preferred: dict[int, type[Any]] = {}
    for mod_name, mod in list(sys.modules.items()):
        obj = vars(mod).get(name) if mod is not None else None
        if isinstance(obj, type) and hasattr(obj, "__karu_model_spec__"):
            found[id(obj)] = obj
            if package and mod_name.startswith(package + "."):
                preferred[id(obj)] = obj
    pool = preferred or found
    if len(pool) > 1:
        raise ValueError(
            f"Relation target {name!r} is ambiguous ({len(pool)} models share that name); "
            "pass target= explicitly."
        )
    return next(iter(pool.values()), None)


def _eval_with_model_lookup(owner_cls: type[Any], evaluate: Any, localns: dict[str, Any]) -> Any:
    """Run ``evaluate()``; on ``NameError`` resolve the missing name to a model and retry."""
    for _ in range(8):
        try:
            return evaluate()
        except NameError as exc:
            name = exc.name
            target = _find_model_by_name(owner_cls, name) if name else None
            if name is None or target is None:
                raise
            localns[name] = target
    return evaluate()


def resolve_relation_target(owner_cls: type[Any], rel_name: str) -> type[Any] | None:
    """Lazily re-evaluate a model's relation annotation to resolve forward/self references.

    Names imported only under ``TYPE_CHECKING`` are resolved at first use by looking up the model
    class by name in loaded modules (the relation target must be imported somewhere by then).
    """
    localns: dict[str, Any] = {owner_cls.__name__: owner_cls}
    try:
        hints = _eval_with_model_lookup(
            owner_cls,
            lambda: get_type_hints(owner_cls, localns=localns, include_extras=True),
            localns,
        )
    except NameError:
        hints = {}
    if (
        rel_name in hints
        and (found := _extract_target_type(unwrap_annotated(hints[rel_name])[0])) is not None
    ):
        return found
    for base in owner_cls.__mro__:
        if rel_name not in (anns := inspect.get_annotations(base)):
            continue
        ann = anns[rel_name]
        if isinstance(ann, str):
            base_mod = sys.modules.get(getattr(base, "__module__", ""))
            globalns = dict(vars(base_mod)) if base_mod is not None else {}
            globalns.setdefault(owner_cls.__name__, owner_cls)
            try:
                ann = _eval_with_model_lookup(
                    owner_cls,
                    lambda ann=ann, globalns=globalns: eval(ann, globalns, localns),  # noqa: S307
                    localns,
                )
            except NameError:
                return None
        return _extract_target_type(unwrap_annotated(ann)[0])
    return None
