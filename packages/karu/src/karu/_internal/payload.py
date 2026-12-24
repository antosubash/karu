"""Store jobs and queued events as JSON, and rebuild them on the worker."""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import sys
from collections.abc import Iterator, Mapping
from functools import lru_cache
from typing import Any, get_args, get_type_hints

from pydantic import (
    BaseModel,
    RootModel,
    Secret,
    SecretBytes,
    SecretStr,
    TypeAdapter,
    ValidationError,
)
from pydantic.errors import PydanticUserError
from pydantic_core import PydanticSerializationError

from karu._internal.json import decode_json, encode_json

__all__ = ["from_payload", "to_payload"]


def to_payload(obj: Any, *, computed: bool = False, excluded: bool = False) -> dict[str, Any]:
    """Return the state of a job or event as a JSON object.

    ``computed`` is for a payload that ``from_payload`` never reads: it adds the dataclass fields
    that ``__init__`` doesn't take, and dumps a Pydantic model as an API response would.
    ``excluded`` keeps the fields that a Pydantic model leaves out of its dumps.
    """
    raw: Any
    if callable(getattr(obj, "to_payload", None)):
        raw = obj.to_payload()
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        raw = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj) if f.init or computed}
    elif isinstance(obj, BaseModel):
        raw = obj.model_dump(mode="json") if computed else _model_fields(obj, excluded)
    elif isinstance(obj, Mapping):
        raw = obj
    elif hasattr(obj, "__dict__"):
        raw = {k: v for k, v in vars(obj).items() if not k.startswith("_") and not callable(v)}
    elif not any(vars(cls).get("__slots__") for cls in type(obj).__mro__):
        raw = {}  # it has no state
    else:
        raise TypeError(
            f"Can't store {type(obj).__qualname__} on a queue: make it a dataclass or give it a "
            "to_payload() method."
        )
    data = dict(raw) if computed else _plain(dict(raw), excluded)
    decoded: dict[str, Any] = decode_json(encode_json(data))
    return decoded


def _plain(value: Any, excluded: bool, rebuilt: bool = False) -> Any:
    """Replace the Pydantic models in ``value`` by their fields, and refuse what JSON would lose.

    ``rebuilt`` is True inside a Pydantic model, which validation rebuilds as a whole.
    """
    if isinstance(value, Secret | SecretStr | SecretBytes):
        raise TypeError("JSON would mask a secret: pass an id, and read the secret in the worker.")
    if isinstance(value, RootModel):
        return _plain(value.root, excluded, True)
    if isinstance(value, BaseModel):
        return _model_fields(value, excluded)
    if isinstance(value, Mapping):
        return {key: _plain(item, excluded, rebuilt) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_plain(item, excluded, rebuilt) for item in value]
    if rebuilt and getattr(value, "_karu_hidden_fields", ()):
        raise TypeError(
            f"{type(value).__qualname__} has hidden columns, which JSON leaves out: pass its id."
        )
    if (
        dataclasses.is_dataclass(value)
        and not isinstance(value, type)
        and not hasattr(value, "_karu_hidden_fields")  # a database model
        and not hasattr(value, "__karu_json__")
    ):
        fields = dataclasses.fields(value)
        return {f.name: _plain(getattr(value, f.name), excluded, rebuilt) for f in fields}
    return value


def _model_fields(model: BaseModel, excluded: bool) -> dict[str, Any]:
    """Return a model's own values: what a custom serializer writes may not validate again."""
    declared = type(model).model_fields
    data = {
        name: _plain(value, excluded, True)
        for name, value in model
        if excluded or name not in declared or not declared[name].exclude
    }
    try:
        encode_json(data)
    except PydanticSerializationError:  # a type that only its serializer can write
        dumped = model.model_dump(mode="json", by_alias=False)
        data = {n: v if _is_json(v) else dumped.get(n, v) for n, v in data.items()}
    return data


def _is_json(value: Any) -> bool:
    try:
        encode_json(value)
    except PydanticSerializationError:
        return False
    return True


def from_payload(cls: Any, payload: Mapping[str, Any]) -> Any:
    """Rebuild an instance of ``cls``, converting each value to the type its parameter declares."""
    data = dict(payload)
    if callable(getattr(cls, "from_payload", None)):
        return cls.from_payload(data)
    if inspect.isclass(cls) and issubclass(cls, BaseModel):
        return cls.model_validate(data, by_alias=True, by_name=True)
    if cls is dict:
        return data
    if dataclasses.is_dataclass(cls):
        hints = _type_hints(cls)
        names = {f.name for f in dataclasses.fields(cls) if f.init}
        data = {name: value for name, value in data.items() if name in names}
    else:
        hints = _type_hints(getattr(cls, "__karu_job_fn__", cls.__init__))
    return cls(**{name: _convert(value, hints.get(name, Any)) for name, value in data.items()})


@lru_cache(maxsize=512)
def _type_hints(obj: Any) -> dict[str, Any]:
    """Return resolved annotations, leaving out any that only exist for type checkers."""
    with contextlib.suppress(Exception):
        return get_type_hints(obj)
    owners = reversed(obj.__mro__) if inspect.isclass(obj) else (inspect.unwrap(obj),)
    hints: dict[str, Any] = {}
    for owner in owners:
        for name, annotation in _annotations(owner).items():
            probe = type("_Probe", (), {"__annotations__": {name: annotation}})
            module = inspect.getmodule(owner)
            try:
                hints.update(get_type_hints(probe, globalns=vars(module) if module else None))
            except Exception:
                hints.pop(name, None)
    return hints


def _annotations(obj: Any) -> dict[str, Any]:
    if sys.version_info >= (3, 14):
        import annotationlib

        # Annotations are evaluated here, and a name that can't be found must not raise.
        return annotationlib.get_annotations(obj, format=annotationlib.Format.FORWARDREF)
    return inspect.get_annotations(obj)


def _convert(value: Any, hint: Any) -> Any:
    """Turn a JSON value back into ``hint``, or return it as it is when it doesn't fit.

    Annotations aren't enforced when a job is created either, so a mismatch is no error.
    """
    if value is None or hint is Any:
        return value
    try:
        adapter = _adapter(hint)
        if adapter is None:
            return value
        converted = adapter.validate_python(value, by_alias=True, by_name=True)
        # Pydantic validates an Iterable only while it is read, and only once.
        return list(converted) if isinstance(converted, Iterator) else converted
    except (ValidationError, PydanticUserError, TypeError):
        return value


@lru_cache(maxsize=512)
def _adapter(hint: Any) -> TypeAdapter[Any] | None:
    """Return the adapter of ``hint``, or None for a type that can't be rebuilt from JSON."""
    if _holds_database_model(hint, set()):
        return None
    try:
        return TypeAdapter(hint)
    except PydanticUserError:
        return None


def _holds_database_model(hint: Any, seen: set[int]) -> bool:
    """Whether ``hint`` includes a ``karu.model`` class.

    JSON leaves out a model's hidden columns. A model rebuilt without them looks complete, and
    saving it would erase them.
    """
    if id(hint) in seen:
        return False
    seen.add(id(hint))
    if hasattr(hint, "_karu_hidden_fields"):
        return True
    parts = list(get_args(hint))
    if inspect.isclass(hint) and (dataclasses.is_dataclass(hint) or issubclass(hint, BaseModel)):
        parts.extend(_type_hints(hint).values())
    return any(_holds_database_model(part, seen) for part in parts)
