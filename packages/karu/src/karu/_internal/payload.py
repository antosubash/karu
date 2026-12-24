"""Store jobs and queued events as JSON, and rebuild them on the worker."""

from __future__ import annotations

import contextlib
import dataclasses
import inspect
import sys
from collections import deque
from collections.abc import Generator, Iterator, Mapping
from enum import Enum
from functools import lru_cache
from typing import Any, Optional, get_args, get_type_hints, is_typeddict

from pydantic import (
    BaseModel,
    ConfigDict,
    EncodedBytes,
    EncodedStr,
    PlainSerializer,
    RootModel,
    Secret,
    SecretBytes,
    SecretStr,
    TypeAdapter,
    ValidationError,
    WrapSerializer,
)
from pydantic.errors import PydanticUserError
from pydantic_core import PydanticSerializationError

from karu._internal.json import decode_json, dropped_fields, encode_json

__all__ = ["check_payload", "from_payload", "to_payload"]

_SERIALIZERS = (EncodedBytes, EncodedStr, PlainSerializer, WrapSerializer)


def to_payload(obj: Any, *, computed: bool = False, excluded: bool = False) -> dict[str, Any]:
    """Return the state of a job or event as a JSON object.

    ``computed`` is for a payload that ``from_payload`` never reads: it adds the dataclass fields
    that ``__init__`` doesn't take, and dumps a Pydantic model as an API response would.
    ``excluded`` is for jobs: a Pydantic model keeps the fields that its dumps leave out.
    """
    raw: Any
    if callable(getattr(obj, "to_payload", None)):
        with contextlib.nullcontext() if computed else _refusing_lost_columns():
            raw = obj.to_payload()
    elif computed and getattr(obj, "__karu_refuse_queue__", False):
        raw = obj.__karu_json__()  # a database model, as an API response shows it
    elif dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        if not computed:
            _refuse_hidden_columns(obj)
        hidden = getattr(obj, "_karu_hidden_fields", ())
        fields = (f for f in dataclasses.fields(obj) if computed or f.init)
        raw = {f.name: getattr(obj, f.name) for f in fields if f.name not in hidden}
    elif isinstance(obj, BaseModel) and computed:
        raw = obj.model_dump(mode="json")
    elif isinstance(obj, BaseModel | Mapping):
        raw = obj
    elif hasattr(obj, "__dict__"):
        raw = {k: v for k, v in vars(obj).items() if not k.startswith("_") and not callable(v)}
    elif not isinstance(obj, tuple) and not any(
        vars(cls).get("__slots__") for cls in type(obj).__mro__
    ):
        raw = {}  # it has no state
    else:
        raise TypeError(
            f"Can't store {type(obj).__qualname__} on a queue: make it a dataclass or give it a "
            "to_payload() method."
        )
    data = dict(raw) if computed else _plain(raw, excluded)
    decoded: dict[str, Any] = decode_json(encode_json(data))
    return decoded


def _plain(value: Any, excluded: bool, in_model: bool = False) -> Any:
    """Prepare ``value`` for ``encode_json``, and refuse what the worker couldn't rebuild.

    ``in_model`` is True inside a Pydantic model, which validation rebuilds as a whole.
    """
    if isinstance(value, Secret | SecretStr | SecretBytes):
        raise TypeError("JSON would mask a secret: pass an id, and look the secret up from it.")
    if isinstance(value, RootModel):
        return _plain(value.root, excluded, True)
    if isinstance(value, BaseModel):
        return _model_state(value, excluded)
    if isinstance(value, Mapping):
        return {
            k.value if isinstance(k, Enum) else k: _plain(v, excluded, in_model)
            for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset | deque):
        return [_plain(item, excluded, in_model) for item in value]
    if in_model or getattr(value, "__karu_refuse_queue__", False):
        _refuse_hidden_columns(value)
    if (
        dataclasses.is_dataclass(value)
        and not isinstance(value, type)
        and not hasattr(value, "_karu_hidden_fields")  # a database model
        and not hasattr(value, "__karu_json__")
    ):
        fields = dataclasses.fields(value)
        return {f.name: _plain(getattr(value, f.name), excluded, in_model) for f in fields}
    return value


def _refuse_hidden_columns(value: Any) -> None:
    if getattr(value, "__karu_refuse_queue__", False):
        raise _hidden_columns_error(type(value))


def _hidden_columns_error(model: type[Any]) -> TypeError:
    return TypeError(f"A queue doesn't store a database model ({model.__qualname__}): pass its id.")


@contextlib.contextmanager
def _refusing_lost_columns() -> Generator[None]:
    """Refuse a Pydantic dump of a model with hidden columns, whatever becomes of the dump."""
    with dropped_fields() as dropped:
        yield
    if dropped:
        raise _hidden_columns_error(dropped[0])


def _dump(model: BaseModel, **options: Any) -> dict[str, Any]:
    with _refusing_lost_columns():
        return model.model_dump(by_alias=False, round_trip=True, **options)


def _model_state(model: BaseModel, excluded: bool) -> dict[str, Any]:
    """Return the fields of a Pydantic model in the form that its validation reads.

    That is what Pydantic dumps, except in a job: there ``@field_serializer`` is taken to be for
    display, and excluded fields are kept.
    """
    declared = type(model).model_fields
    custom = model.__pydantic_decorators__
    kept = {
        name: value
        for name, value in model
        if excluded or name not in declared or not declared[name].exclude
    }
    if custom.model_serializers and not excluded:
        _plain(_dump(model), excluded)  # to find secrets
        return _dump(model, mode="json")
    decorated = {n for d in custom.field_serializers.values() for n in d.info.fields}
    state: dict[str, Any] = {}
    for name, value in kept.items():
        metadata = declared[name].metadata if name in declared else ()
        typed = any(isinstance(item, _SERIALIZERS) for item in metadata)
        if typed or (name in decorated and not excluded):
            state[name] = _dump_field(model, name, value)
            continue
        plain = _plain(value, excluded, True)
        display = name in decorated or bool(custom.model_serializers)
        if excluded and (display or _holds_model(value)) and _is_json(plain):
            state[name] = plain
        else:
            state[name] = _dump_field(model, name, plain)
    return state


def _dump_field(model: BaseModel, name: str, default: Any) -> Any:
    """Return what Pydantic dumps for one field, or ``default`` if it can't or doesn't dump it."""
    try:
        dumped = _dump(model, mode="json", include={name}, warnings=False)
    except PydanticSerializationError:
        return default
    return dumped.get(name, default)


def _holds_model(value: Any) -> bool:
    if isinstance(value, Mapping):
        return any(map(_holds_model, value.values()))
    if isinstance(value, list | tuple | set | frozenset | deque):
        return any(map(_holds_model, value))
    if hasattr(value, "_karu_hidden_fields"):  # reading a relation that isn't loaded raises
        return False
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return any(_holds_model(getattr(value, f.name)) for f in dataclasses.fields(value))
    return isinstance(value, BaseModel)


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
        # Stored by field name; only a custom to_payload() may have used the aliases.
        by_alias = callable(getattr(cls, "to_payload", None))
        return cls.model_validate(data, by_alias=by_alias, by_name=True)
    if cls is dict:
        return data
    if dataclasses.is_dataclass(cls):
        hints = _type_hints(cls)
        names = {f.name for f in dataclasses.fields(cls) if f.init}
        data = {name: value for name, value in data.items() if name in names}
    else:
        hints = _type_hints(getattr(cls, "__karu_job_fn__", cls.__init__))
    return cls(**{n: _convert(v, hints.get(n, Any)) for n, v in data.items()})


def check_payload(cls: Any, payload: Mapping[str, Any]) -> None:
    """Raise ``TypeError`` if the worker couldn't build ``cls`` from ``payload`` as declared.

    A custom ``from_payload()`` decides for itself. The message names arguments and types, never
    a value or Pydantic's message, which may repeat a secret.
    """
    if cls is dict or callable(getattr(cls, "from_payload", None)):
        return
    data = dict(payload)
    if inspect.isclass(cls) and issubclass(cls, BaseModel):
        by_alias = callable(getattr(cls, "to_payload", None))
        try:
            cls.model_validate(data, by_alias=by_alias, by_name=True)
        except ValidationError as exc:
            known = cls.model_fields
            wrong = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]} & known.keys())
            raise TypeError(f"invalid {', '.join(wrong) or 'arguments'}") from None
        return
    function = getattr(cls, "__karu_job_fn__", None)
    if dataclasses.is_dataclass(cls):
        names = {f.name for f in dataclasses.fields(cls) if f.init}
        data = {name: value for name, value in data.items() if name in names}
    try:
        signature = inspect.signature(function or cls)
    except ValueError:
        return  # a subclass of a builtin, which has none
    signature.bind(**data)  # a missing or unknown argument raises TypeError
    hints = _type_hints(cls if dataclasses.is_dataclass(cls) else function or cls.__init__)
    problems = []
    for name, value in data.items():
        parameter = signature.parameters.get(name)
        if value is None and parameter is not None and parameter.default is None:
            continue
        hint = hints.get(name, Any)
        try:
            adapter = _adapter(hint)
            if adapter is not None:
                adapter.validate_python(value, by_alias=False, by_name=True)
        except ValidationError:
            expected = hint.__name__ if isinstance(hint, type) else str(hint)
            problems.append(f"{name}: expected {expected.replace('typing.', '')}")
        except (PydanticUserError, TypeError):
            pass  # a type that can't be checked
    if problems:
        raise TypeError("; ".join(problems))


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
        converted = adapter.validate_python(value, by_alias=False, by_name=True)
        if isinstance(converted, Iterator):
            # Pydantic validates an Iterable only while it is read, and only once.
            return list(converted) if isinstance(value, list) else value
        return converted
    except (ValidationError, PydanticUserError, TypeError):
        return value


@lru_cache(maxsize=512)
def _adapter(hint: Any) -> TypeAdapter[Any] | None:
    """Return the adapter of ``hint``, or None for a type that can't be rebuilt from JSON."""
    try:
        if any(map(is_typeddict, (hint, *get_args(hint)))):
            # Keep the keys that a TypedDict doesn't declare. Pydantic takes no config for the
            # TypedDict itself, but does for a union with it.
            adapter = TypeAdapter(Optional[hint], config=ConfigDict(extra="allow"))  # noqa: UP045
        else:
            adapter = TypeAdapter(hint)
    except PydanticUserError:
        return None
    return None if _holds_database_model(adapter.core_schema) else adapter


def _holds_database_model(schema: Any) -> bool:
    """Whether a Pydantic core schema includes a database model.

    JSON leaves out a model's hidden columns. A model rebuilt without them looks complete, and
    saving it would erase them.
    """
    if isinstance(schema, dict):
        return hasattr(schema.get("cls"), "_karu_hidden_fields") or any(
            _holds_database_model(part) for part in schema.values()
        )
    return isinstance(schema, list | tuple) and any(map(_holds_database_model, schema))
