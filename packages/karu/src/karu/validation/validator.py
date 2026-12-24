"""Two-phase Pydantic v2 validator with raw-bytes JSON fast path and Precognition support."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from karu._internal.json import UNSET, Sometimes, decode_client_json
from karu._internal.scope import get_attr_without_masking
from karu.middleware.input import ConvertEmptyStrings, TrimStrings
from karu.validation._format import (
    call_hook,
    extract_pydantic_errors,
    path_has_failed,
    run_phase_0,
    to_plain_mapping,
)
from karu.validation.errors import ValidationError, model_dont_flash, scrub_old_input
from karu.validation.precognition import (
    PrecognitionShortCircuit,
    filter_precognition_errors,
    is_precognition_request,
    parse_validate_only,
    precognition_field_selected,
)
from karu.validation.rule import FieldRule, ValidationContext, expand_field_paths, run_rule

_MAYBE_NOT_FINITE_RE = re.compile(rb"NaN|Infinity|\d[eE]\+?\d|(?<!\d)\d{300}")

__all__ = ["can_use_raw_json_fast_path", "validate", "validate_request"]


def can_use_raw_json_fast_path(request: Any, raw_bytes: bytes) -> bool:
    """Return True when raw JSON bytes can go directly into pydantic-core validate_json()."""
    transforms = getattr(request, "_transforms", ())
    for fn in transforms:
        owner = getattr(fn, "__self__", None)
        if not isinstance(owner, (TrimStrings, ConvertEmptyStrings)):
            return False
        if getattr(owner, "_except", ()):
            return False
    if not transforms:
        return True
    return not any(token in raw_bytes for token in (b'""', b'" ', b' "', b"\\t", b"\\n", b"\\r"))


def _merge_validated_defaults(raw: Mapping[str, Any], validated: Any) -> Mapping[str, Any]:
    """Fill omitted top-level keys in raw from Phase 1 validated defaults (skipping UNSET)."""
    defaults = to_plain_mapping(validated, None)
    if not defaults:
        return raw
    merged = dict(raw)
    changed = False
    for key, val in defaults.items():
        if key in merged:
            continue
        if val is UNSET or (isinstance(val, Sometimes) and not val.is_set):
            continue
        merged[key] = val
        changed = True
    return merged if changed else raw


async def _run_phase_2(
    rules: Sequence[FieldRule],
    data: Mapping[str, Any],
    failed_paths: set[str],
    errors: dict[str, list[str]],
    *,
    ctx_base: ValidationContext,
    validate_only: Sequence[str] | None,
) -> None:
    for entry in rules:
        targets = expand_field_paths(entry.name, data)
        if not targets and "*" not in entry.name:
            targets = [(entry.name, None)]
        for concrete_path, val in targets:
            if not precognition_field_selected(concrete_path, validate_only):
                continue
            if path_has_failed(concrete_path, failed_paths):
                continue
            ctx = ValidationContext(
                request=ctx_base.request,
                app=ctx_base.app,
                db=ctx_base.db,
                hasher=ctx_base.hasher,
                user=ctx_base.user,
                data=data,
                field_path=concrete_path,
                model=ctx_base.model,
            )
            for rule in entry.rules:
                msgs = await run_rule(rule, val, ctx)
                if msgs:
                    errors.setdefault(concrete_path, []).extend(msgs)


async def validate[T](
    cls: type[T],
    data: Mapping[str, Any] | bytes | str,
    *inline_rules: FieldRule,
    bag: str = "default",
    request: Any = None,
    app: Any = None,
    db: Any = None,
    hasher: Any = None,
    user: Any = None,
    validate_only: Sequence[str] | None = None,
    precognitive: bool = False,
    _use_validate_json: bool = False,
) -> T:
    """Run two-phase Pydantic v2 + async rules validation and return the validated model."""
    adapter: TypeAdapter[T] = TypeAdapter(cls)
    errors: dict[str, list[str]] = {}
    failed_paths: set[str] = set()
    validated: T | None = None
    submitted_mapping: Mapping[str, Any] | None = data if isinstance(data, Mapping) else None
    mapping_for_rules: Mapping[str, Any] = (
        submitted_mapping if submitted_mapping is not None else {}
    )

    try:
        if _use_validate_json or isinstance(data, (bytes, bytearray, str)):
            raw = data if isinstance(data, (bytes, bytearray, str)) else b""
            validated = adapter.validate_json(raw)
        else:
            validated = adapter.validate_python(data)
    except PydanticValidationError as exc:
        errors, failed_paths = extract_pydantic_errors(exc, cls)

    all_rules: list[FieldRule] = []
    cls_rules = call_hook(cls, "rules")
    if isinstance(cls_rules, Sequence):
        all_rules.extend(r for r in cls_rules if isinstance(r, FieldRule))
    all_rules.extend(inline_rules)

    if all_rules:
        if submitted_mapping is None and isinstance(data, (bytes, bytearray, str)):
            try:
                raw_payload: bytes | str = bytes(data) if isinstance(data, bytearray) else data
                decoded = decode_client_json(raw_payload)
            except ValueError:
                decoded = None
            if isinstance(decoded, Mapping):
                submitted_mapping = decoded
                mapping_for_rules = decoded
        if submitted_mapping is not None:
            rules_data = (
                _merge_validated_defaults(submitted_mapping, validated)
                if validated is not None
                else submitted_mapping
            )
        elif validated is not None:
            rules_data = to_plain_mapping(validated, None)
            mapping_for_rules = rules_data
        else:
            rules_data = mapping_for_rules
        resolved_app = app if app is not None else getattr(request, "app", None)
        resolved_user = user
        if resolved_user is None and request is not None:
            user_attr = getattr(request, "user", None)
            resolved_user = user_attr() if callable(user_attr) else user_attr
        ctx = ValidationContext(
            request=request,
            app=resolved_app,
            db=(
                db
                if db is not None
                else (
                    get_attr_without_masking(resolved_app, "db")
                    if resolved_app is not None
                    else None
                )
            ),
            hasher=(
                hasher
                if hasher is not None
                else (
                    get_attr_without_masking(resolved_app, "hasher")
                    if resolved_app is not None
                    else None
                )
            ),
            user=resolved_user,
            data=rules_data,
            model=cls,
        )
        await _run_phase_2(
            all_rules,
            rules_data,
            failed_paths,
            errors,
            ctx_base=ctx,
            validate_only=validate_only,
        )

    if precognitive:
        filtered = filter_precognition_errors(errors, validate_only)
        if filtered:
            raise ValidationError(
                filtered,
                bag=bag,
                dont_flash=model_dont_flash(cls),
                old_input=mapping_for_rules,
                precognitive=True,
            )
        raise PrecognitionShortCircuit()

    if errors:
        old_data = scrub_old_input(mapping_for_rules, model_cls=cls)
        raise ValidationError(
            errors,
            bag=bag,
            dont_flash=model_dont_flash(cls),
            old_input=old_data,
            precognitive=False,
        )

    if validated is None:
        raise RuntimeError("Validation completed without producing a value.")
    return validated


async def validate_request[T](
    request: Any,
    cls: type[T],
    *inline_rules: FieldRule,
    bag: str = "default",
    query_only: bool = False,
) -> T:
    """Validate an HTTP Request with Phase 0 authorize(), JSON fast path, and Precognition."""
    if isinstance(request, type) and not hasattr(request, "headers"):
        raise TypeError(
            "validate_request expects (request, model_cls), not (model_cls, request). "
            "Swap the arguments or call `await request.validate(ModelCls)`."
        )
    await run_phase_0(cls, request)

    if bag == "default":
        header_bag = request.headers.get("x-inertia-error-bag", "").strip()
        if header_bag:
            bag = header_bag
    precog = is_precognition_request(request)
    validate_only = parse_validate_only(request) if precog else None

    if query_only:
        from karu.web.form import multidict_to_dict

        payload = multidict_to_dict(
            list(request.query_params.multi_items()), getattr(request, "_transforms", ())
        )
        return await validate(
            cls,
            payload,
            *inline_rules,
            bag=bag,
            request=request,
            validate_only=validate_only,
            precognitive=precog,
        )

    if request.is_json and not request.query_params:
        raw_bytes = await request.body()
        if raw_bytes and can_use_raw_json_fast_path(request, raw_bytes):
            if _MAYBE_NOT_FINITE_RE.search(raw_bytes):
                await request.json()  # a bad request for NaN, Infinity and 1e999
            return await validate(
                cls,
                raw_bytes,
                *inline_rules,
                bag=bag,
                request=request,
                validate_only=validate_only,
                precognitive=precog,
                _use_validate_json=True,
            )

    merged = await request.all_input()
    return await validate(
        cls,
        merged,
        *inline_rules,
        bag=bag,
        request=request,
        validate_only=validate_only,
        precognitive=precog,
    )
