"""Two-phase Pydantic v2 validator with raw-bytes JSON fast path and Precognition support."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Collection, Generator, Iterable, Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import tzinfo
from types import NoneType
from typing import Any

from pydantic import BaseModel, TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import to_json

from karu._internal.annotations import adapter_for, field_infos
from karu._internal.errors import BadRequestError, HttpError
from karu._internal.json import decode_json
from karu._internal.password_fields import spelling
from karu._internal.scope import current_unit, get_attr_without_masking
from karu.dates._tz import app_timezone
from karu.middleware.input import EmptyToNone, TrimStrings
from karu.validation._blank import Keys, replaced, with_defaults
from karu.validation._format import (
    extract_pydantic_errors,
    model_rules,
    path_has_failed,
    problem_message,
    run_phase_0,
)
from karu.validation._items import ReceivedItems, may_change_input, too_many_items
from karu.validation._moments import Problem, read_moments
from karu.validation._storable import may_be_unstorable, unstorable_values
from karu.validation._typed import (
    UNRESOLVED,
    FieldTarget,
    Source,
    as_plain,
    locate,
    locate_one,
    plain_fields,
)
from karu.validation.errors import ValidationError, has_secret_values, model_dont_flash
from karu.validation.precognition import (
    FieldSelection,
    PrecognitionShortCircuit,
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
from karu.web._json_size import check_json_values
from karu.web.body import Limits

__all__ = ["can_use_raw_json_fast_path", "validate", "validate_request"]


_FORM_TYPES = ("application/x-www-form-urlencoded", "multipart/form-data")

_UNSAFE_RAW_JSON_BYTES_RE = re.compile(
    rb"\\[tnrfu]"
    # What else str.strip() removes, in UTF-8: U+0085, U+00A0, U+1680, U+2000 to U+200A,
    # U+2028, U+2029, U+202F, U+205F and U+3000.
    rb"|\xc2[\x85\xa0]|\xe1\x9a\x80|\xe2\x80[\x80-\x8a\xa8\xa9\xaf]|\xe2\x81\x9f|\xe3\x80\x80"
)

# Matches a JSON byte sequence where every string literal is non-empty and has no leading or
# trailing ASCII whitespace/control bytes, while allowing structural whitespace outside quotes.
_SAFE_JSON_STRINGS_RE = re.compile(
    rb'[^"]*+(?:"(?![\x00-\x20])(?:[^"\\]++|\\.)++(?<![\x00-\x20])"[^"]*+)*+'
)


# A ``FailFast`` list shows one blank item at a time, so the passes over the input are bounded.
_BLANK_PASSES = 20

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
    return not all(isinstance(owner, (TrimStrings, EmptyToNone)) for owner in owners)


def can_use_raw_json_fast_path(request: Any, raw_bytes: bytes) -> bool:
    """Return True when raw JSON bytes can go directly into pydantic-core validate_json()."""
    transforms = getattr(request, "_transforms", ())
    if not transforms:
        return True
    if _has_custom_transform(request):
        return False
    if _UNSAFE_RAW_JSON_BYTES_RE.search(raw_bytes) is not None:
        return False
    return b'"' not in raw_bytes or _SAFE_JSON_STRINGS_RE.fullmatch(raw_bytes) is not None


def _blank_paths(request: Any) -> Collection[str]:
    """Return the fields that the client left blank, as they are read from the request."""
    owners = (getattr(fn, "__self__", None) for fn in getattr(request, "_transforms", ()))
    found = [owner.paths for owner in owners if isinstance(owner, EmptyToNone)]
    return found[0] if len(found) == 1 else set().union(*found)


def _locate_field(*args: Any) -> list[FieldTarget]:
    return [locate_one(*args)]  # which is also there when the client sent it in another form


def _rule_targets(
    entry: FieldRule, base: ValidationContext, received: ReceivedItems | None
) -> Iterator[tuple[list[Any], Iterable[tuple[ValidationContext, FieldTarget]]]]:
    """Yield the rules of an entry with the fields that they apply to."""
    is_wildcard = "*" in entry.name.split(".")
    find = locate if is_wildcard else _locate_field
    located = find(base.model, base.submitted, entry.name, base.branches)
    sent = ((base, target) for target in located)
    if received is None or not is_wildcard:
        yield list(entry.rules), sent
        return
    # Only the input has a confirmation, so what counts is that the client sent the same twice.
    yield [rule for rule in entry.rules if isinstance(rule, Confirmed)], sent
    if others := [rule for rule in entry.rules if not isinstance(rule, Confirmed)]:
        yield others, received.targets(entry.name)


async def _run_phase_2(
    rules: Sequence[FieldRule],
    base: ValidationContext,
    errors: dict[str, list[str]],
    unchecked: set[str],
    validate_only: Sequence[str] | None,
) -> None:
    """Add the errors of all rules to ``errors``.

    A path that may stand for the items inside it is added to ``unchecked``.
    """
    failed_paths = frozenset(errors)
    selection = None if validate_only is None else FieldSelection(validate_only)
    received: ReceivedItems | None = None
    has_wildcard = any("*" in entry.name.split(".") for entry in rules)
    if has_wildcard and base.validated is not UNRESOLVED and may_change_input(base.model):
        received = ReceivedItems(base)
    checked: list[FieldRule] = []
    for entry in rules:
        if excess := too_many_items(base, entry.name, received):
            path, message = excess
            unchecked.add(path)
            if not path_has_failed(path, frozenset(errors)):
                errors[path] = [message]
        else:
            checked.append(entry)
    groups = (group for entry in checked for group in _rule_targets(entry, base, received))
    for group_rules, targets in groups:
        values: list[Any] = []
        contexts: list[ValidationContext] = []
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
                default = target.final_value(base.validated, base.parsed_items)
                value = None if default is UNRESOLVED else as_plain(default)
            values.append(value)
            contexts.append(replace(origin, field_path=target.path, target=target))
        for rule in group_rules:
            if len(contexts) > 1 and callable(getattr(rule, "check_many", None)):
                outcomes = await rule.check_many(values, contexts)
                results = [normalize_rule_result(outcome) for outcome in outcomes]
            else:
                pairs = zip(values, contexts, strict=True)
                results = [await run_rule(rule, value, ctx) for value, ctx in pairs]
            for ctx, messages in zip(contexts, results, strict=True):
                # Several items may share the path of their list, and one message is enough.
                shared = ctx.submitted is not base.submitted
                known = errors.get(ctx.field_path, ()) if shared else ()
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
    blanks: Collection[str] = ()
    """The paths of the fields that the client left blank, which are ``None`` in the content."""
    filled: Collection[str] = ()
    """The blank paths that hold ``""`` again, because it is the default."""
    dropped: Sequence[Keys] = ()
    """Where blank fields were left out of the content, so that defaults apply."""
    zone: tzinfo | None = None
    """The zone of dates and times that name none; ``None`` leaves them as they are."""
    zone_required: bool = False
    """Whether the client has to name the zone, as an API client does."""
    storable: bool = False
    """Whether every value is known to fit a database column."""

    @classmethod
    def of(cls, data: Any) -> _Input:
        if isinstance(data, str):
            data = data.encode("utf-8", "surrogatepass")
        elif isinstance(data, bytearray):
            data = bytes(data)
        if isinstance(data, bytes):
            return cls(data, storable=not may_be_unstorable(data))
        return data if isinstance(data, _Input) else cls(data)

    def moments(self, cls: Any) -> tuple[Any, list[Problem]]:
        """Return the content as Pydantic reads it, and the moments that can't be used."""
        content = self.content
        if self.zone is None:
            return content, []
        decoded = _decode_or_none(content) if isinstance(content, bytes) else content
        read, problems = read_moments(cls, decoded, self.zone, strict=self.zone_required)
        return (content if read is decoded else read), problems

    def validated_by(self, cls: Any, adapter: TypeAdapter[Any]) -> Any:
        content, _ = self.moments(cls)
        if isinstance(content, bytes):
            return adapter.validate_json(content)
        if self.from_json or isinstance(self.content, bytes):
            # Strict models accept more from JSON than from Python objects.
            return adapter.validate_json(to_json(content, inf_nan_mode="constants"))
        return adapter.validate_python(content)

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
            and err["loc"][0] in self.content  # a blank field may have been left out
            and err["input"] == self.content[err["loc"][0]]  # and not something inside it
            and not isinstance(err["input"], (list, dict, NoneType))  # brackets made these
        }
        return replace(self, content={**self.content, **lone}) if lone else None


def _run_phase_1(
    cls: Any, adapter: TypeAdapter[Any], data: _Input, passes: int = _BLANK_PASSES
) -> tuple[_Input, Any, PydanticValidationError | None]:
    """Return the input as Pydantic read it, and the validated model or the error."""
    try:
        return data, data.validated_by(cls, adapter), None
    except PydanticValidationError as exc:
        if (with_lists := data.with_lists(exc)) is not None:
            # A validator that expects text may fail in any way on a list.
            with contextlib.suppress(Exception):
                return _run_phase_1(cls, adapter, with_lists, passes)
        if (
            (data.blanks or data.filled)
            and passes
            and (read := with_defaults(cls, data.content, data.blanks, data.filled, exc))
            is not None
        ):
            content, filled, dropped = read
            again = replace(
                data,
                content=content,
                blanks=set(data.blanks) - filled,
                filled=filled,
                dropped=[*data.dropped, *dropped],
            )
            return _run_phase_1(cls, adapter, again, passes - 1)
        return data, UNRESOLVED, exc


def _rule_data(cls: Any, submitted: Any, validated: Any) -> dict[str, Any]:
    """Return the submitted input, with the model's values for the fields left out of it."""
    if not isinstance(submitted, Mapping):
        submitted = {}
    defaults = plain_fields(validated)
    if not isinstance(defaults, Mapping):
        defaults = {}
    data = {**{name: defaults[name] for name in defaults if name not in submitted}, **submitted}
    for name in field_infos(cls).keys() & submitted.keys():
        used = locate_one(cls, submitted, (name,)).value
        if used is UNRESOLVED:  # the model reads the field from an alias only
            used = defaults.get(name)
        data[name] = used
    return data


def _requested_errors(
    cls: Any,
    submitted: Any,
    errors: Mapping[str, list[str]],
    unchecked: Collection[str],
    validate_only: Sequence[str] | None,
) -> dict[str, list[str]]:
    """Return the errors that the client asked for, each under the name that it used."""
    if validate_only is None:
        return dict(errors)
    selection = FieldSelection(validate_only)

    def _asked_for(path: str) -> bool:
        return selection.includes(path) or selection.has_inside(path)

    branches: dict[tuple[str, ...], Any] = {}
    named: dict[str, list[str]] = {}
    for path, messages in errors.items():
        name = ".".join(locate_one(cls, submitted, path.split("."), branches).names)
        called = name if _asked_for(name) and not _asked_for(path) else path
        if selection.includes(called) or (path in unchecked and selection.has_inside(called)):
            named.setdefault(called, []).extend(messages)
    return named


def _confirmation_names(
    cls: Any, submitted: Any, rules: Sequence[FieldRule], secrets: Collection[str]
) -> Iterator[str]:
    """Yield the keys that repeat a secret under a name given to ``Confirmed``."""
    secrets = frozenset(map(spelling, secrets))
    for entry in rules:
        for rule in entry.rules:
            if isinstance(rule, Confirmed) and rule.confirmation_field:
                names = (entry.name, rule.confirmation_field)
                if any(spelling(name.rpartition(".")[2]) in secrets for name in names):
                    for target in (hit for name in names for hit in locate(cls, submitted, name)):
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
    if isinstance(cls, (Mapping, list, str, bytes, bytearray, BaseModel)) or (
        isinstance(data, type) and issubclass(data, BaseModel)
    ):
        raise TypeError("validate expects (model_cls, data), not (data, model_cls). Swap them.")
    active_request = request
    if active_request is None and (unit := current_unit()) is not None:
        active_request = unit.request
    if precognitive is None:
        precognitive = not _inside_hook.get() and is_precognition_request(active_request)
        if precognitive and validate_only is None:
            validate_only = parse_validate_only(active_request)

    given = _Input.of(data)
    from_json = given.from_json or isinstance(given.content, bytes)
    used, validated, failure = _run_phase_1(cls, adapter_for(cls), given)
    rules = [*model_rules(cls), *inline_rules]
    _, unusable = used.moments(cls)
    has_checks = rules or precognitive or unusable or not used.storable
    if failure is None and not has_checks:
        return validated
    data = used.content
    errors, unchecked = extract_pydantic_errors(failure, cls) if failure else ({}, set())
    for problem in unusable:
        errors[problem.path] = [problem_message(cls, problem)]

    submitted = data
    if isinstance(data, bytes):
        submitted = _decode_or_none(data) if rules or errors or not used.storable else None
    elif not isinstance(data, (Mapping, list)):
        submitted = Source(as_plain(validated), by_name=True)
    if not used.storable and not isinstance(submitted, Source):  # which no client sent
        for problem in unstorable_values(cls, validated, Source(submitted, from_json)):
            if not path_has_failed(problem.path, errors):
                errors[problem.path] = [problem_message(cls, problem)]
    old_input = submitted if isinstance(submitted, Mapping) else {}
    if used.dropped and isinstance(submitted, Mapping):
        old_input = replaced(old_input, dict.fromkeys(used.dropped))
    if isinstance(submitted, Source):  # which has its secrets in the clear
        old_input = {name: getattr(validated, name) for name in field_infos(type(validated))}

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
            submitted=(
                submitted
                if isinstance(submitted, Source)
                else Source(submitted, from_json, zone=used.zone)
            ),
        )
        # The handler goes on with this model after ``final=False``, so then all of it is checked.
        only = validate_only if final else None
        with _running_hook():
            await _run_phase_2(rules, base, errors, unchecked, only)

    if precognitive:
        requested = _requested_errors(cls, submitted, errors, unchecked, validate_only)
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
            old_input={} if has_secret_values(cls) else old_input,
            precognitive=precognitive,
        )
    return validated


_DEFAULT_MAX_JSON_VALUES = Limits().max_values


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
    if callable(getattr(cls, "authorize", None)):
        with _running_hook():
            await run_phase_0(cls, request)

    if bag == "default":
        raw_headers = getattr(request.headers, "raw", None)
        if raw_headers is not None:
            for name, value in raw_headers:
                if name == b"x-inertia-error-bag":
                    bag = value.decode("latin-1").strip() or bag
                    break
        else:
            bag = request.headers.get("x-inertia-error-bag", "").strip() or bag
    is_json = not query_only and request.is_json
    reads_body = not query_only and request.method not in ("GET", "HEAD")
    other_type = reads_body and not is_json and request.content_type not in _FORM_TYPES
    if other_type and await request.peek_body(1):  # which would be ignored
        raise HttpError(
            "The request body must be JSON or a form.",
            status_code=415,
            reason="unsupported-media-type",
        )

    payload: Any
    repeatable: Collection[str] = ()
    storable = False
    if query_only:
        from karu.web.form import multidict_to_dict

        query = list(request.query_params.multi_items())
        payload = multidict_to_dict(
            query, getattr(request, "_transforms", ()), getattr(request, "limits", None)
        )
        repeatable = payload.keys()
    elif is_json:
        raw = await request.body()
        # The raw bytes may go to Pydantic as they are, which json() never sees.
        limits = getattr(request, "limits", None)
        check_json_values(
            raw, limits.max_values if limits is not None else _DEFAULT_MAX_JSON_VALUES
        )
        raw_query = getattr(request, "raw_query", None)
        storable = not (_has_custom_transform(request) or may_be_unstorable(raw))
        has_query = bool(raw_query) if isinstance(raw_query, bytes) else bool(request.query_params)
        if not raw:
            payload = await request.all_input()
            repeatable = payload.keys()
        elif not has_query and can_use_raw_json_fast_path(request, raw):
            payload = raw
        elif isinstance(body := await request.json(), Mapping):
            payload = await request.all_input()
            repeatable = payload.keys() - body.keys()
            storable = storable and not repeatable
        else:
            payload = body
    else:
        payload = await request.all_input()
        repeatable = payload.keys()

    # A page's form leaves out the time zone of a date and time; an API client may not.
    from_page = not getattr(request, "_json_only", False) and (
        not is_json
        or bool(getattr(request, "is_inertia", False))
        or is_precognition_request(request)
    )

    try:
        return await validate(
            cls,
            _Input(
                payload,
                is_json and not _has_custom_transform(request),
                repeatable,
                _blank_paths(request),
                zone=app_timezone(),
                zone_required=not from_page,
                storable=storable,
            ),
            *inline_rules,
            bag=bag,
            request=request,
            final=final,
        )
    except ValidationError as exc:
        if isinstance(payload, bytes) and "__root__" in exc.errors:
            try:
                decode_json(payload)
            except ValueError:
                raise BadRequestError("Invalid JSON request body.") from exc
        exc.of_query = request.method in ("GET", "HEAD")
        raise
