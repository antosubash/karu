"""Two-phase Pydantic v2 validator with raw-bytes JSON fast path and Precognition support."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import MISSING, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import to_json

from karu._internal.annotations import field_infos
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
from karu.validation._typed import UNRESOLVED, adapter_for, locate, locate_one
from karu.validation.errors import ValidationError, model_dont_flash
from karu.validation.precognition import (
    FieldSelection,
    PrecognitionShortCircuit,
    filter_precognition_errors,
    is_precognition_request,
    parse_validate_only,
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


_LIST_ERRORS = frozenset(
    {"deque_type", "list_type", "sequence_str", "set_type", "frozen_set_type", "tuple_type"}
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


async def _run_phase_2(
    rules: Sequence[FieldRule],
    submitted: Any,
    errors: dict[str, list[str]],
    *,
    base: ValidationContext,
    validate_only: Sequence[str] | None,
) -> None:
    failed_paths = frozenset(errors)
    selection = None if validate_only is None else FieldSelection(validate_only)
    for entry in rules:
        values: list[Any] = []
        contexts: list[ValidationContext] = []
        for target in locate(base.model, submitted, entry.name, base.branches):
            if selection is not None and not selection.includes(target.path):
                continue
            if path_has_failed(target.path, failed_paths):
                continue
            value = target.value
            if value is UNRESOLVED:
                default = target.final_value(base.validated, base.parsed_items)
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


@dataclass(frozen=True, slots=True)
class _RequestData:
    """A request's input, with what decides how Pydantic should read it."""

    content: Any
    from_json: bool
    repeatable: Collection[str]
    """The keys that came from a query string or form, where a key is repeated for each item."""

    def validated_by(self, adapter: TypeAdapter[Any]) -> Any:
        if isinstance(self.content, bytes):
            return adapter.validate_json(self.content)
        if self.from_json:  # strict models accept more from JSON than from Python objects
            return adapter.validate_json(to_json(self.content, inf_nan_mode="constants"))
        return adapter.validate_python(self.content)

    def with_lists(self, exc: PydanticValidationError) -> _RequestData | None:
        """Put a list around each plain value that Pydantic wanted a list for.

        Such a value is the only item that the client sent for the key.
        """
        keys = {err["loc"][0] for err in exc.errors() if err["type"] in _LIST_ERRORS and err["loc"]}
        lone = {
            key: [self.content[key]]
            for key in keys.intersection(self.repeatable)
            if self.content[key] is not None and not isinstance(self.content[key], list)
        }
        return replace(self, content={**self.content, **lone}) if lone else None


def _run_phase_1(
    adapter: TypeAdapter[Any], data: Any
) -> tuple[Any, Any, PydanticValidationError | None]:
    """Return the input as Pydantic read it, and the validated model or the error."""
    try:
        if isinstance(data, _RequestData):
            return data.content, data.validated_by(adapter), None
        if isinstance(data, (bytes, bytearray, str)):
            return data, adapter.validate_json(data), None
        return data, adapter.validate_python(data), None
    except PydanticValidationError as exc:
        if not isinstance(data, _RequestData):
            return data, UNRESOLVED, exc
        if (with_lists := data.with_lists(exc)) is not None:
            return _run_phase_1(adapter, with_lists)
        return data.content, UNRESOLVED, exc


def _rule_data(cls: Any, submitted: Mapping[str, Any], validated: Any) -> dict[str, Any]:
    """Return the submitted input, with the model's values for the fields left out of it."""
    defaults = {k: v for k, v in to_plain_mapping(validated).items() if v is not MISSING}
    data = {**defaults, **submitted}
    for name in field_infos(cls).keys() & submitted.keys():
        used = locate_one(cls, submitted, (name,)).value
        if used is UNRESOLVED:  # the model reads the field from an alias only
            used = defaults.get(name)
        data[name] = used
    return data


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

    data, validated, failure = _run_phase_1(adapter_for(cls), data)
    errors, unchecked = extract_pydantic_errors(failure, cls) if failure else ({}, set())

    rules = [*model_rules(cls), *inline_rules]
    submitted = data
    if isinstance(data, (bytes, bytearray, str)):
        submitted = _decode_or_none(data) if rules or errors else None
    elif not isinstance(data, (Mapping, list)):
        submitted = to_plain_mapping(validated)
    old_input = submitted if isinstance(submitted, Mapping) else {}

    if rules:
        resolved_app = app if app is not None else getattr(request, "app", None)
        base = ValidationContext(
            request=request,
            app=resolved_app,
            db=db if db is not None else get_attr_without_masking(resolved_app, "db"),
            hasher=(
                hasher if hasher is not None else get_attr_without_masking(resolved_app, "hasher")
            ),
            user=user if user is not None else request_user(request),
            model=cls,
            validated=validated,
            submitted=submitted,
        )
        base.data = _rule_data(cls, old_input, validated)
        await _run_phase_2(rules, submitted, errors, base=base, validate_only=validate_only)

    if precognitive:
        requested = filter_precognition_errors(errors, validate_only, unchecked=unchecked)
        # With an error elsewhere there is no model, so the handler can't go on to a later call.
        if not requested and (final or errors):
            raise PrecognitionShortCircuit()
        errors = requested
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
    repeatable: Collection[str] = ()
    if query_only:
        from karu.web.form import multidict_to_dict

        query = list(request.query_params.multi_items())
        payload = multidict_to_dict(query, getattr(request, "_transforms", ()))
        repeatable = payload.keys()
    elif is_json:
        raw = await request.body()
        if raw and not request.query_params and can_use_raw_json_fast_path(request, raw):
            payload = raw
        elif isinstance(body := await request.json(), Mapping):
            payload = await request.all_input()
            repeatable = payload.keys() - body.keys()
        else:
            payload = body
    else:
        payload = await request.all_input()
        repeatable = payload.keys()

    return await validate(
        cls,
        _RequestData(payload, is_json, repeatable),
        *inline_rules,
        bag=bag,
        request=request,
        final=final,
    )
