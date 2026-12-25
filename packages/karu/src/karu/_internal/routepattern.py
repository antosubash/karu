"""Route pattern parser, specificity ranking, conflict matrix, and URL formatting."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

type SegmentKind = Literal["static", "param", "optional_param", "wildcard"]

WEBSOCKET_METHOD = "WEBSOCKET"
_PARAM_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
PARAM_TYPE_PATTERNS: Mapping[str, re.Pattern[str]] = {
    "int": re.compile(r"^\d+$"),
    "float": re.compile(r"^-?\d+(?:\.\d+)?$"),
    "bool": re.compile(r"^(?:true|false|1|0)$", re.IGNORECASE),
    "uuid": re.compile(
        r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    ),
    "alpha": re.compile(r"^[A-Za-z]+$"),
    "slug": re.compile(r"^[A-Za-z0-9_-]+$"),
}
VALID_PARAM_TYPES = frozenset((*PARAM_TYPE_PATTERNS, "str"))


def _parse_param_token(token: str, part: str, uri: str, label: str) -> tuple[str, str | None]:
    name, sep, ptype = token.partition(":")
    param_type: str | None = ptype if sep else None
    if not _PARAM_NAME_RE.match(name) or (
        param_type is not None and param_type not in VALID_PARAM_TYPES
    ):
        raise ValueError(f"Invalid {label} {part!r} in {uri!r}")
    return name, param_type


@dataclass(frozen=True, slots=True)
class Segment:
    kind: SegmentKind
    value: str
    param_type: str | None = None


@dataclass(frozen=True, slots=True)
class CompiledPattern:
    raw: str
    segments: tuple[Segment, ...]
    param_names: tuple[str, ...]
    has_wildcard: bool
    has_optional: bool


def normalize_path(path: str) -> str:
    """Give a request path one leading slash and no trailing slash, keeping any spaces."""
    return "/" + path.strip("/")


def normalize_uri(uri: str) -> str:
    """Normalize a configured route URI like ``normalize_path``, and trim outer whitespace."""
    return normalize_path(uri.strip())


def parse_pattern(uri: str) -> CompiledPattern:
    """Parse a Karu route pattern like '/users/{user}/posts/{page?}' or '/files/{path:path}'."""
    normalized = normalize_uri(uri)
    if normalized == "/":
        return CompiledPattern(
            raw="/",
            segments=(),
            param_names=(),
            has_wildcard=False,
            has_optional=False,
        )

    parts = normalized[1:].split("/")
    segments: list[Segment] = []
    param_names: list[str] = []
    seen_params: set[str] = set()
    has_wildcard = False
    has_optional = False

    for idx, part in enumerate(parts):
        if not part:
            raise ValueError(f"Invalid empty segment in route pattern {uri!r}")
        if part.startswith("{") and part.endswith("}"):
            inner = part[1:-1]
            if inner.endswith("..."):
                raise ValueError(
                    f"Wildcard parameter {part!r} in {uri!r} is now written '{{{inner[:-3]}:path}}'"
                )
            if inner.endswith(":path"):
                name = inner.removesuffix(":path")
                if not _PARAM_NAME_RE.match(name):
                    raise ValueError(f"Invalid wildcard parameter {part!r} in {uri!r}")
                if idx != len(parts) - 1:
                    raise ValueError(f"Wildcard parameter {part!r} must be last in {uri!r}")
                if has_optional:
                    raise ValueError(f"Wildcard cannot follow optional param in {uri!r}")
                if name in seen_params:
                    raise ValueError(f"Duplicate parameter {name!r} in {uri!r}")
                seen_params.add(name)
                param_names.append(name)
                segments.append(Segment(kind="wildcard", value=name))
                has_wildcard = True
            elif inner.endswith("?"):
                name, param_type = _parse_param_token(inner[:-1], part, uri, "optional parameter")
                if idx != len(parts) - 1 and not all(
                    p.startswith("{") and p.endswith("?}") for p in parts[idx + 1 :]
                ):
                    raise ValueError(f"Optional parameter {part!r} must be trailing in {uri!r}")
                if name in seen_params:
                    raise ValueError(f"Duplicate parameter {name!r} in {uri!r}")
                seen_params.add(name)
                param_names.append(name)
                segments.append(Segment(kind="optional_param", value=name, param_type=param_type))
                has_optional = True
            else:
                name, param_type = _parse_param_token(inner, part, uri, "parameter")
                if has_optional:
                    raise ValueError(
                        f"Required parameter {part!r} cannot follow optional param in {uri!r}"
                    )
                if name in seen_params:
                    raise ValueError(f"Duplicate parameter {name!r} in {uri!r}")
                seen_params.add(name)
                param_names.append(name)
                segments.append(Segment(kind="param", value=name, param_type=param_type))
        elif "{" in part or "}" in part:
            raise ValueError(f"Malformed segment {part!r} in route pattern {uri!r}")
        else:
            segments.append(Segment(kind="static", value=part))

    return CompiledPattern(
        raw=normalized,
        segments=tuple(segments),
        param_names=tuple(param_names),
        has_wildcard=has_wildcard,
        has_optional=has_optional,
    )


def expand_optional_segments(pattern: CompiledPattern) -> tuple[tuple[Segment, ...], ...]:
    """Expand trailing optional parameters into concrete segment tuples."""
    if not pattern.has_optional:
        return (pattern.segments,)
    first_opt = next(i for i, s in enumerate(pattern.segments) if s.kind == "optional_param")
    variants: list[tuple[Segment, ...]] = []
    for end in range(first_opt, len(pattern.segments) + 1):
        segs = tuple(
            Segment(kind="param", value=s.value, param_type=s.param_type)
            if s.kind == "optional_param"
            else s
            for s in pattern.segments[:end]
        )
        variants.append(segs)
    return tuple(variants)


@dataclass(frozen=True, slots=True)
class PatternConstraint:
    """A constraint made from a regular expression, so its answer never changes."""

    pattern: re.Pattern[str]

    def __call__(self, value: str) -> bool:
        return self.pattern.fullmatch(value) is not None


type Constraints = Mapping[str, Callable[[str], bool]]


def _cannot_meet(a: Segment, b: Segment, a_limits: Constraints, b_limits: Constraints) -> bool:
    """Return True if no path part can match both segments."""
    if a.kind == "static" and b.kind == "static":
        return a.value != b.value
    if b.kind == "static":
        a, b, b_limits = b, a, a_limits
    accepts = b_limits.get(b.value) if a.kind == "static" else None
    # Another callable may depend on what isn't loaded yet, so it settles nothing.
    return isinstance(accepts, PatternConstraint) and not accepts(a.value)


def _variants_conflict(
    a: tuple[Segment, ...],
    b: tuple[Segment, ...],
    a_limits: Constraints,
    b_limits: Constraints,
) -> bool:
    """Return True if two concrete patterns match overlapping paths ambiguously."""
    a_wild = bool(a and a[-1].kind == "wildcard")
    b_wild = bool(b and b[-1].kind == "wildcard")

    if not a_wild and not b_wild:
        if len(a) != len(b):
            return False
        a_more = False
        b_more = False
        for sa, sb in zip(a, b, strict=True):
            if _cannot_meet(sa, sb, a_limits, b_limits):
                return False
            if sa.kind == "static" and sb.kind != "static":
                a_more = True
            elif sb.kind == "static" and sa.kind != "static":
                b_more = True
        # Identical specificity (both False or both True -> ambiguous overlap)
        return a_more == b_more

    prefix_len = min(len(a) - (1 if a_wild else 0), len(b) - (1 if b_wild else 0))
    for i in range(prefix_len):
        if _cannot_meet(a[i], b[i], a_limits, b_limits):
            return False
    if a_wild and b_wild:
        # Both wildcards conflict only when their non-wildcard prefixes are equally specific.
        if len(a) != len(b):
            return False
        a_static = sum(1 for s in a[:-1] if s.kind == "static")
        b_static = sum(1 for s in b[:-1] if s.kind == "static")
        return a_static == b_static
    return False


def patterns_conflict(
    a: CompiledPattern,
    b: CompiledPattern,
    a_limits: Constraints | None = None,
    b_limits: Constraints | None = None,
) -> bool:
    """Boot-time conflict check between two route patterns and their parameter constraints."""
    for va in expand_optional_segments(a):
        for vb in expand_optional_segments(b):
            if _variants_conflict(va, vb, a_limits or {}, b_limits or {}):
                return True
    return False


def specificity_key(pattern: CompiledPattern) -> tuple[int, int, tuple[int, ...], int]:
    """Higher tuple wins during route matching (static > param > wildcard)."""
    if pattern.has_wildcard:
        wild_flag = 0
        static_count = sum(1 for s in pattern.segments[:-1] if s.kind == "static")
        weights = tuple(2 if s.kind == "static" else 1 for s in pattern.segments[:-1])
    else:
        wild_flag = 1
        static_count = sum(1 for s in pattern.segments if s.kind == "static")
        weights = tuple(2 if s.kind == "static" else 1 for s in pattern.segments)
    return (wild_flag, static_count, weights, len(pattern.segments))


def match_segments(
    segments: tuple[Segment, ...],
    path_parts: tuple[str, ...],
    constraints: Mapping[str, Callable[[str], bool]] | None = None,
) -> dict[str, str] | None:
    """Attempt to match path_parts against concrete segments (no optional_param)."""
    has_wild = bool(segments and segments[-1].kind == "wildcard")
    if has_wild:
        prefix = segments[:-1]
        if len(path_parts) < len(prefix):
            return None
        params: dict[str, str] = {}
        for seg, part in zip(prefix, path_parts[: len(prefix)], strict=True):
            if seg.kind == "static":
                if seg.value != part:
                    return None
            else:
                if constraints and seg.value in constraints and not constraints[seg.value](part):
                    return None
                params[seg.value] = part
        wild_name = segments[-1].value
        wild_val = "/".join(path_parts[len(prefix) :])
        if constraints and wild_name in constraints and not constraints[wild_name](wild_val):
            return None
        params[wild_name] = wild_val
        return params

    if len(path_parts) != len(segments):
        return None
    params = {}
    for seg, part in zip(segments, path_parts, strict=True):
        if seg.kind == "static":
            if seg.value != part:
                return None
        else:
            if constraints and seg.value in constraints and not constraints[seg.value](part):
                return None
            params[seg.value] = part
    return params


def format_pattern(pattern: CompiledPattern, params: Mapping[str, Any]) -> str:
    """Render a compiled route pattern with URL-encoded parameter values."""
    parts: list[str] = []
    for seg in pattern.segments:
        if seg.kind == "static":
            parts.append(seg.value)
        elif seg.kind == "optional_param":
            if seg.value in params and params[seg.value] is not None:
                parts.append(quote(str(params[seg.value]), safe=""))
        elif seg.kind == "wildcard":
            if seg.value not in params:
                raise KeyError(f"Missing wildcard parameter {seg.value!r} for {pattern.raw!r}")
            raw_val = str(params[seg.value]).lstrip("/")
            parts.append("/".join(quote(piece, safe="") for piece in raw_val.split("/")))
        else:
            if seg.value not in params:
                raise KeyError(f"Missing route parameter {seg.value!r} for {pattern.raw!r}")
            parts.append(quote(str(params[seg.value]), safe=""))
    return "/" + "/".join(parts) if parts else "/"
