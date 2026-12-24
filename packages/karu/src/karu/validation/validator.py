"""Two-phase Pydantic v2 validator with raw-bytes JSON fast path and Precognition support."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from pydantic import MISSING, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import to_json

from karu._internal.json import decode_json
from karu._internal.scope import current_unit, get_attr_without_masking
from karu.middleware.input import ConvertEmptyStrings, TrimStrings
from karu.validation._format import (
    extract_pydantic_errors,
    model_rules,
    path_has_failed,
    run_phase_0,
    to_plain_mapping,
)
from karu.validation._typed import UNRESOLVED, locate, read_validated, wrap_single_values
from karu.validation.errors import ValidationError, model_dont_flash
from karu.validation.precognition import (
    PrecognitionShortCircuit,
    filter_precognition_errors,
    is_precognition_request,
    parse_validate_only,
    precognition_field_selected,
)
from karu.validation.rule import (
    FieldRule,
    ValidationContext,
    normalize_rule_result,
    request_user,
    run_rule,
)

__all__ = ["can_use_raw_json_fast_path", "validate", "validate_request"]


_MAY_NEED_TRIMMING_RE = re.compile(
    rb'""|" | "|\\[tnrfu]'
    # What else str.strip() removes, in UTF-8: U+0085, U+00A0, U+1680, U+2000 to U+200A,
    # U+2028, U+2029, U+202F, U+205F and U+3000.
    rb"|\xc2[\x85\xa0]|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80"
)


def can_use_raw_json_fast_path(request: Any, raw_bytes: bytes) -> bool:
    """Return True when raw JSON bytes can go directly into pydantic-core validate_json()."""
    transforms = getattr(request, "_transforms", ())
    for fn in transforms:
        owner = getattr(fn, "__self__", None)
        if not isinstance(owner, (TrimStrings, ConvertEmptyStrings)):
            return False
        if getattr(owner, "_except", ()):
            return False
    return not transforms or _MAY_NEED_TRIMMING_RE.search(raw_bytes) is None


def _merge_validated_defaults(raw: Mapping[str, Any], validated: Any) -> Mapping[str, Any]:
    """Fill omitted top-level keys in raw from Phase 1 validated defaults (skipping MISSING)."""
    defaults = to_plain_mapping(validated)
    if not defaults:
        return raw
    merged = dict(raw)
    changed = False
    for key, val in defaults.items():
        if key in merged:
            continue
        if val is MISSING:
            continue
        merged[key] = val
        changed = True
    return merged if changed else raw


async def _run_phase_2(
    rules: Sequence[FieldRule],
    submitted: Any,
    errors: dict[str, list[str]],
    *,
    base: ValidationContext,
    validate_only: Sequence[str] | None,
) -> None:
    failed_paths = frozenset(errors)
    for entry in rules:
        values: list[Any] = []
        contexts: list[ValidationContext] = []
        for target in locate(base.model, submitted, entry.name):
            if not precognition_field_selected(target.path, validate_only):
                continue
            if path_has_failed(target.path, failed_paths):
                continue
            value = target.value
            if value is UNRESOLVED:
                default = read_validated(base.validated, target.names)
                value = None if default is UNRESOLVED else default
            values.append(value)
            contexts.append(replace(base, field_path=target.path, target=target))
        for rule in entry.rules:
            if len(contexts) > 1 and callable(getattr(rule, "check_many", None)):
                outcomes = await rule.check_many(values, contexts)
                results = [normalize_rule_result(outcome) for outcome in outcomes]
            else:
                pairs = zip(values, contexts, strict=True)
                results = [await run_rule(rule, value, ctx) for value, ctx in pairs]
            for ctx, messages in zip(contexts, results, strict=True):
                if messages:
                    errors.setdefault(ctx.field_path, []).extend(messages)


def _decode_or_none(data: bytes | bytearray | str) -> Any:
    try:
        return decode_json(bytes(data) if isinstance(data, bytearray) else data)
    except ValueError:
        return None


def _app_service(app: Any, name: str) -> Any:
    return get_attr_without_masking(app, name) if app is not None else None


async def validate[T](
    cls: type[T],
    data: Any,
    *inline_rules: FieldRule,
    bag: str = "default",
    request: Any = None,
    app: Any = None,
    db: Any = None,
    hasher: Any = None,
    user: Any = None,
    validate_only: Sequence[str] | None = None,
    precognitive: bool = False,
    final: bool = True,
    _from_json: bool = False,
) -> T:
    """Run two-phase Pydantic v2 + async rules validation and return the validated model.

    During a Precognition request, passing validation ends the handler. Pass ``final=False``
    when the handler validates something else afterwards.
    """
    active_request = request
    if active_request is None and (unit := current_unit()) is not None:
        active_request = unit.request
    if active_request is not None and is_precognition_request(active_request):
        precognitive = True
        if validate_only is None:
            validate_only = parse_validate_only(active_request)

    adapter: TypeAdapter[T] = TypeAdapter(cls)
    errors: dict[str, list[str]] = {}
    unchecked: set[str] = set()
    validated: Any = UNRESOLVED
    is_raw_json = isinstance(data, (bytes, bytearray, str))
    try:
        if is_raw_json:
            validated = adapter.validate_json(data)
        elif _from_json:  # strict models accept more from JSON than from Python objects
            validated = adapter.validate_json(to_json(data, inf_nan_mode="constants"))
        else:
            validated = adapter.validate_python(data)
    except PydanticValidationError as exc:
        errors, unchecked = extract_pydantic_errors(exc, cls)

    rules = [*model_rules(cls), *inline_rules]
    submitted = data
    if is_raw_json:
        submitted = _decode_or_none(data) if rules or errors else None
    elif not isinstance(data, (Mapping, list)):
        submitted = to_plain_mapping(validated)
    old_input = submitted if isinstance(submitted, Mapping) else {}

    if rules:
        resolved_app = app if app is not None else getattr(request, "app", None)
        base = ValidationContext(
            request=request,
            app=resolved_app,
            db=db if db is not None else _app_service(resolved_app, "db"),
            hasher=hasher if hasher is not None else _app_service(resolved_app, "hasher"),
            user=user if user is not None else request_user(request),
            data=_merge_validated_defaults(old_input, validated),
            model=cls,
            validated=validated,
        )
        await _run_phase_2(rules, submitted, errors, base=base, validate_only=validate_only)

    if precognitive:
        requested = filter_precognition_errors(errors, validate_only, unchecked=unchecked)
        if final and not requested:
            raise PrecognitionShortCircuit()
        errors = requested or errors  # without a validated model the handler can't go on
    if errors:
        raise ValidationError(
            errors,
            bag=bag,
            dont_flash=model_dont_flash(cls),
            old_input=old_input,
            precognitive=precognitive,
        )
    return validated


async def validate_request[T](
    request: Any,
    cls: type[T],
    *inline_rules: FieldRule,
    bag: str = "default",
    query_only: bool = False,
    final: bool = True,
) -> T:
    """Validate an HTTP Request with Phase 0 authorize(), JSON fast path, and Precognition."""
    if isinstance(request, type) and not hasattr(request, "headers"):
        raise TypeError(
            "validate_request expects (request, model_cls), not (model_cls, request). "
            "Swap the arguments or call `await request.validate(ModelCls)`."
        )
    await run_phase_0(cls, request)

    if bag == "default":
        bag = request.headers.get("x-inertia-error-bag", "").strip() or bag
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    is_json = not query_only and (
        content_type == "application/json" or content_type.endswith("+json")
    )

    payload: Any
    if query_only:
        from karu.web.form import multidict_to_dict

        query = list(request.query_params.multi_items())
        payload = multidict_to_dict(query, getattr(request, "_transforms", ()))
        payload = wrap_single_values(cls, payload, payload.keys())
    elif is_json:
        raw = await request.body()
        if raw and not request.query_params and can_use_raw_json_fast_path(request, raw):
            payload = raw
        elif isinstance(body := await request.json(), Mapping):
            payload = await request.all_input()
            payload = wrap_single_values(cls, payload, payload.keys() - body.keys())
        else:
            payload = body
    else:
        payload = await request.all_input()
        payload = wrap_single_values(cls, payload, payload.keys())

    return await validate(
        cls, payload, *inline_rules, bag=bag, request=request, final=final, _from_json=is_json
    )
