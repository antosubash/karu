"""Cryptography errors and redacted Encrypted[T] / Hidden[T] wrapper types."""

from __future__ import annotations

from typing import Any, ClassVar, get_args

import pydantic
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import core_schema

from karu._internal.errors import KaruError
from karu._internal.json import _refuse_secret

__all__ = [
    "CryptError",
    "DecryptError",
    "Encrypted",
    "Hidden",
    "InvalidPayloadError",
    "MissingKeyError",
]


class CryptError(KaruError):
    """Base error for Karu encryption, key parsing, and decryption failures."""


class MissingKeyError(CryptError):
    """Raised when no encryption or signing key is configured."""


class InvalidPayloadError(CryptError):
    """Raised when an encrypted envelope is malformed or truncated."""


class DecryptError(CryptError):
    """Raised when ciphertext fails authentication or decoding under all keys."""


class _Redacted[T]:
    """Holds a value that never shows in ``repr()`` or ``str()``."""

    __slots__ = ("_value",)

    def __init__(self, value: T) -> None:
        self._value = value

    @property
    def value(self) -> T:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, _Redacted) and type(other) is type(self):
            return bool(self._value == other._value)
        return NotImplemented

    def __repr__(self) -> str:
        return f"{type(self).__name__}('**********')"

    def __str__(self) -> str:
        return "**********"


class Encrypted[T](_Redacted[T]):
    """Wrapper marking encrypted values: redacted repr/str and fail-closed JSON."""

    __slots__ = ()
    __karu_refuse_json__: ClassVar[bool] = True

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source: Any, handler: pydantic.GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        args = get_args(source)
        inner_type = args[0] if args else Any
        inner_schema = handler.generate_schema(inner_type)

        def _validate(
            value: Any, inner_handler: core_schema.ValidatorFunctionWrapHandler
        ) -> Encrypted[Any]:
            raw = value._value if isinstance(value, cls) else value
            return cls(inner_handler(raw))

        def _serialize(value: Encrypted[Any], info: core_schema.SerializationInfo) -> Any:
            if info.mode == "json":
                _refuse_secret(value)
            return value

        return core_schema.no_info_wrap_validator_function(
            _validate,
            inner_schema,
            serialization=core_schema.plain_serializer_function_ser_schema(
                _serialize,
                info_arg=True,
                when_used="unless-none",
            ),
        )

    @classmethod
    def __get_pydantic_json_schema__(
        cls,
        schema: core_schema.CoreSchema,
        handler: pydantic.GetJsonSchemaHandler,
    ) -> JsonSchemaValue:
        resolved = handler.resolve_ref_schema(handler(schema))
        out: JsonSchemaValue = {**resolved, "format": "password", "writeOnly": True}
        if handler.mode == "serialization" and "type" not in out:
            out["type"] = "string"
        return out


class Hidden[T](_Redacted[T]):
    """Wrapper marking hidden values: redacted repr/str and log scrubber marker."""

    __slots__ = ()
    __karu_hidden__: ClassVar[bool] = True
