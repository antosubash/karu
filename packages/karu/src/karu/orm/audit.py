"""Opt-in mixin for automatic field-level audit logging on SQLAlchemy ORM models."""

from __future__ import annotations

from typing import Any, ClassVar

__all__ = ["Auditable"]


class Auditable:
    """Opt a model into automatic field-level audit logging when ``Options(audit=...)`` is set.

    Override ``__audit_type__`` to customize the recorded ``entity_type`` name (defaults to
    the class name), ``__audit_exclude__`` to omit fields from diffs completely, or
    ``__audit_redact__`` to record that a field changed while replacing its values with
    ``[REDACTED]``. Columns marked ``info=orm.HIDDEN``, ``EncryptedText`` columns,
    ``SecretStr`` values, and keys matching ``log_secret_keys`` are always redacted.
    """

    __audit__: ClassVar[bool] = True
    #: ``Any``, so subclasses can narrow these without mutable-override type errors.
    __audit_type__: ClassVar[Any] = None
    __audit_exclude__: ClassVar[Any] = frozenset()
    __audit_redact__: ClassVar[Any] = frozenset()
