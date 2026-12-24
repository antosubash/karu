"""Two-phase Pydantic v2 validator with raw-bytes JSON fast path and Precognition support."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection, Generator, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import NoneType
from typing import Any

from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import to_json

from karu._internal.annotations import adapter_for, field_infos
from karu._internal.hashable import hashable_key
from karu._internal.json import decode_json
from karu._internal.password_fields import spelling
from karu._internal.scope import current_unit, get_attr_without_masking
from karu.middleware.input import ConvertEmptyStrings, TrimStrings
from karu.validation._format import (
    extract_pydantic_errors,
    model_rules,
    path_has_failed,
    run_phase_0,
)
from karu.validation._typed import (
    UNRESOLVED,
    Dumped,
    FieldTarget,
    as_plain,
    locate,
    locate_one,
    read_validated,
)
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
from karu.validation.rules_builtin import Confirmed

__all__ = ["can_use_raw_json_fast_path", "validate", "validate_request"]


_MAY_NEED_TRIMMING_RE = re.compile(
    rb'""|" | "|\\[tnrfu]'
    # What else str.strip() removes, in UTF-8: U+0085, U+00A0, U+1680, U+2000 to U+200A,
    # U+2028, U+2029, U+202F, U+205F and U+3000.
    rb"|\xc2[\x85\xa0]|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80"
)


_inside_hook: ContextVar[bool] = ContextVar("karu_inside_validation_hook", default=False)


@contextlib.contextmanager
def _running_hook() -> Generator[None]:
    """Keep the ``validate()`` calls of a rule or ``authorize()`` from ending live validation."""
    token = _inside_hook.set(True)
    try:
        yield
    finally:
        _inside_hook.reset(token)


_LIST_ERRORS = frozenset(
    {"deque_type", "list_type", "sequence_str", "set_type", "frozen_set_type", "tuple_type"}
)


def _has_custom_transform(request: Any) -> bool:
    """Return True when a transform may have turned a JSON value into any other object."""
    owners = (getattr(fn, "__self__", None) for fn in getattr(request, "_transforms", ()))
    return not all(isinstance(owner, (TrimStrings, ConvertEmptyStrings)) for owner in owners)


def can_use_raw_json_fast_path(request: Any, raw_bytes: bytes) -> bool:
    """Return True when raw JSON bytes can go directly into pydantic-core validate_json()."""
    transforms = getattr(request, "_transforms", ())
    if _has_custom_transform(request):
        return False
    if any(getattr(getattr(fn, "__self__", None), "_except", ()) for fn in transforms):
        return False
    return not transforms or _MAY_NEED_TRIMMING_RE.search(raw_bytes) is None


def _in_sent_order(base: ValidationContext, target: FieldTarget, depth: int) -> FieldTarget:
    """Give an item of the validated model the path that the client knows it by.

    A validator may have sorted or filtered the list, so an item keeps its position only if the
    client sent it there. Otherwise its errors are about the list, which has ``depth`` names.
    """
    sent = locate_one(base.model, base.submitted, target.names[: depth + 1], base.branches)
    if sent.value is not UNRESOLVED:
        received = read_validated(base.validated, sent.names)
        if as_plain(sent.parse(sent.value)) == as_plain(received):
            return replace(target, path=".".join((sent.path, *target.names[depth + 1 :])))
    owner = locate_one(base.model, base.submitted, target.names[:depth], base.branches)
    return replace(target, path=owner.path)


def _unsent(
    base: ValidationContext, received: ValidationContext, pattern: str, sent: Sequence[FieldTarget]
) -> list[FieldTarget]:
    """Return the fields in the validated model whose value isn't one of those the client sent.

    A validator can build a list from other input, and then nobody has checked its items.
    """
    found = locate(received.model, received.submitted, pattern, received.branches)
    unsent = [target for target in found if target.value is not UNRESOLVED]
    known = {hashable_key(target.value) for target in sent}
    unsent = [target for target in unsent if hashable_key(target.value) not in known]
    if unsent:  # parsing is slower, so only when the values as sent don't settle it
        finals = (target.final_value(received.validated, received.parsed_items) for target in sent)
        known = {hashable_key(as_plain(final)) for final in finals if final is not UNRESOLVED}
    depth = pattern.split(".").index("*")
    return [
        _in_sent_order(base, target, depth)
        for target in unsent
        if hashable_key(target.value) not in known
    ]


async def _run_phase_2(
    rules: Sequence[FieldRule],
    submitted: Any,
    errors: dict[str, list[str]],
    unchecked: set[str],
    *,
    base: ValidationContext,
    validate_only: Sequence[str] | None,
) -> None:
    """Add the errors of all rules to ``errors``.

    A path that may stand for the items inside it is added to ``unchecked``.
    """
    failed_paths = frozenset(errors)
    selection = None if validate_only is None else FieldSelection(validate_only)
    received = base  # for the items that only the validated model has
    if base.validated is not UNRESOLVED and any("*" in entry.name for entry in rules):
        received = replace(base, submitted=Dumped(as_plain(base.validated)), branches={})
    for entry in rules:
        values: list[Any] = []
        contexts: list[ValidationContext] = []
        targets = [
            (base, target) for target in locate(base.model, submitted, entry.name, base.branches)
        ]
        if received is not base and "*" in entry.name:
            sent = [target for _, target in targets]
            targets += [(received, target) for target in _unsent(base, received, entry.name, sent)]
        for origin, target in targets:
            paths = {target.path, ".".join(target.names)}  # loc_by_alias decides on one
            if origin is not base:  # the path may be the whole list's, so decide at the end
                unchecked.add(target.path)
            elif selection is not None and not any(map(selection.includes, paths)):
                continue
            if any(path_has_failed(path, failed_paths) for path in paths):
                continue
            value = target.value
            if value is UNRESOLVED:
                default = target.final_value(origin.validated, base.parsed_items)
                value = None if default is UNRESOLVED else as_plain(default)
            values.append(value)
            contexts.append(replace(origin, field_path=target.path, target=target))
        for rule in entry.rules:
            if len(contexts) > 1 and callable(getattr(rule, "check_many", None)):
                outcomes = await rule.check_many(values, contexts)
                results = [normalize_rule_result(outcome) for outcome in outcomes]
            else:
                pairs = zip(values, contexts, strict=True)
                results = [await run_rule(rule, value, ctx) for value, ctx in pairs]
            for ctx, messages in zip(contexts, results, strict=True):
                known = errors.get(ctx.field_path, []) if ctx.submitted is not submitted else []
                if new := [message for message in messages if message not in known]:
                    errors.setdefault(ctx.field_path, []).extend(new)


def _decode_or_none(data: bytes) -> Any:
    try:
        return decode_json(data)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class _Input:
    """What a client sent, with what decides how Pydantic should read it."""

    content: Any
    """Decoded input, or ``bytes`` of JSON."""
    from_json: bool = False
    repeatable: Collection[str] = ()
    """The keys that came from a query string or form, where a key is repeated for each item."""

    @classmethod
    def of(cls, data: Any) -> _Input:
        if isinstance(data, str):
            data = data.encode("utf-8", "surrogatepass")
        elif isinstance(data, bytearray):
            data = bytes(data)
        return data if isinstance(data, _Input) else cls(data)

    def validated_by(self, adapter: TypeAdapter[Any]) -> Any:
        if isinstance(self.content, bytes):
            return adapter.validate_json(self.content)
        if self.from_json:  # strict models accept more from JSON than from Python objects
            return adapter.validate_json(to_json(self.content, inf_nan_mode="constants"))
        return adapter.validate_python(self.content)

    def with_lists(self, exc: PydanticValidationError) -> _Input | None:
        """Put a list around each plain value that Pydantic wanted a list for.

        Such a value is the only item that the client sent for the key.
        """
        lone = {
            err["loc"][0]: [err["input"]]
            for err in exc.errors()
            if err["type"] in _LIST_ERRORS
            and err["loc"]
            and err["loc"][0] in self.repeatable
            and err["input"] == self.content[err["loc"][0]]  # and not something inside it
            and not isinstance(err["input"], (list, NoneType))
        }
        return replace(self, content={**self.content, **lone}) if lone else None


def _run_phase_1(
    adapter: TypeAdapter[Any], data: _Input
) -> tuple[Any, Any, PydanticValidationError | None]:
    """Return the input as Pydantic read it, and the validated model or the error."""
    try:
        return data.content, data.validated_by(adapter), None
    except PydanticValidationError as exc:
        if (with_lists := data.with_lists(exc)) is not None:
            # A validator that expects text may fail in any way on a list.
            with contextlib.suppress(Exception):
                return _run_phase_1(adapter, with_lists)
        return data.content, UNRESOLVED, exc


def _rule_data(cls: Any, submitted: Any, validated: Any) -> dict[str, Any]:
    """Return the submitted input, with the model's values for the fields left out of it."""
    if not isinstance(submitted, Mapping):
        submitted = {}
    defaults = as_plain(validated)
    if not isinstance(defaults, dict):
        defaults = {}
    data = {**defaults, **submitted}
    for name in field_infos(cls).keys() & submitted.keys():
        used = locate_one(cls, submitted, (name,)).value
        if used is UNRESOLVED:  # the model reads the field from an alias only
            used = defaults.get(name)
        data[name] = used
    return data


def _requested_names(
    cls: Any, submitted: Any, paths: Iterable[str], selection: FieldSelection
) -> dict[str, str]:
    """Return what to call each failed path: its field names, if the client asked for those."""

    def _asked_for(path: str) -> bool:
        return selection.includes(path) or selection.has_inside(path)

    branches: dict[tuple[str, ...], Any] = {}
    called: dict[str, str] = {}
    for path in paths:
        name = ".".join(locate_one(cls, submitted, path.split("."), branches).names)
        called[path] = name if _asked_for(name) and not _asked_for(path) else path
    return called


def _confirmation_names(
    cls: Any, submitted: Any, rules: Sequence[FieldRule], secrets: Collection[str]
) -> Iterator[str]:
    """Yield the keys that repeat a secret under a name given to ``Confirmed``."""
    secrets = frozenset(map(spelling, secrets))
    for entry in rules:
        if spelling(entry.name.rpartition(".")[2]) not in secrets:
            continue
        for rule in entry.rules:
            if isinstance(rule, Confirmed) and rule.confirmation_field:
                for target in locate(cls, submitted, rule.confirmation_field):
                    yield target.names[-1]
                    yield target.path.rpartition(".")[2]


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
    precognitive: bool | None = None,
    final: bool = True,
) -> T:
    """Run two-phase Pydantic v2 + async rules validation and return the validated model.

    During a Precognition request, passing validation ends the handler. Pass ``final=False``
    when the handler validates something else afterwards, or ``precognitive=False`` to validate
    as in any other request. A call from a rule or ``authorize()`` always does the latter.
    """
    active_request = request
    if active_request is None and (unit := current_unit()) is not None:
        active_request = unit.request
    if precognitive is None:
        precognitive = not _inside_hook.get() and is_precognition_request(active_request)
        if precognitive and validate_only is None:
            validate_only = parse_validate_only(active_request)

    data, validated, failure = _run_phase_1(adapter_for(cls), _Input.of(data))
    errors, unchecked = extract_pydantic_errors(failure, cls) if failure else ({}, set())

    rules = [*model_rules(cls), *inline_rules]
    submitted = data
    if isinstance(data, bytes):
        submitted = _decode_or_none(data) if rules or errors else None
    elif not isinstance(data, (Mapping, list)):
        submitted = Dumped(as_plain(validated))
    plain = submitted.data if isinstance(submitted, Dumped) else submitted
    old_input = plain if isinstance(plain, Mapping) else {}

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
            data=_rule_data(cls, submitted, validated),
            validated=validated,
            submitted=submitted,
        )
        # The handler goes on with this model after ``final=False``, so then all of it is checked.
        only = validate_only if final else None
        with _running_hook():
            await _run_phase_2(rules, submitted, errors, unchecked, base=base, validate_only=only)

    if precognitive:
        if validate_only is not None:
            called = _requested_names(cls, submitted, errors, FieldSelection(validate_only))
            unchecked = {called.get(path, path) for path in unchecked}
            renamed: dict[str, list[str]] = {}
            for path, messages in errors.items():
                renamed.setdefault(called[path], []).extend(messages)
            errors = renamed
        requested = filter_precognition_errors(errors, validate_only, unchecked=unchecked)
        # With an error elsewhere there is no model, so the handler can't go on to a later call.
        if not requested and (final or errors):
            raise PrecognitionShortCircuit()
        errors = requested
    if errors:
        secrets = model_dont_flash(cls)
        raise ValidationError(
            errors,
            bag=bag,
            dont_flash={*secrets, *_confirmation_names(cls, submitted, rules, secrets)},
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
    with _running_hook():
        await run_phase_0(cls, request)

    if bag == "default":
        bag = request.headers.get("x-inertia-error-bag", "").strip() or bag
    is_json = not query_only and request.is_json

    payload: Any
    repeatable: Collection[str] = ()
    if query_only:
        from karu.web.form import multidict_to_dict

        query = list(request.query_params.multi_items())
        payload = multidict_to_dict(query, getattr(request, "_transforms", ()))
        repeatable = payload.keys()
    elif is_json:
        raw = await request.body()
        if not raw:
            payload = await request.all_input()
            repeatable = payload.keys()
        elif not request.query_params and can_use_raw_json_fast_path(request, raw):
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
        _Input(payload, is_json and not _has_custom_transform(request), repeatable),
        *inline_rules,
        bag=bag,
        request=request,
        final=final,
    )
