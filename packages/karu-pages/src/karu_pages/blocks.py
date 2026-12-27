"""Validation, sanitization, and normalization for page slugs and block trees."""

from __future__ import annotations

import math
import re
import secrets
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import urlsplit

from karu import strings
from karu.i18n import gettext as _

from karu_pages.components import Component, ComponentRegistry, Prop

MAX_BLOCKS_PER_PAGE = 200
MAX_NESTING_DEPTH = 5
MAX_ITEMS_PER_PROP = 50
MAX_SLUG_SEGMENTS = 6

_RESERVED_SLUG_PREFIXES = frozenset({"_media", "_preview", "_forms", "sitemap.xml"})
_LOCALE_VALID = re.compile(r"^[a-z]{2,8}(?:-[a-z0-9]{2,8})*$")
_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_BLOCK_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_SAFE_SCHEMES = frozenset({"http", "https", "mailto"})
_DIRECT_VIDEO_EXTS = (".mp4", ".webm", ".ogg", ".m4v")
_YOUTUBE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{6,32}$")
_VIMEO_ID_RE = re.compile(r"^\d{4,16}$")
_LOOM_ID_RE = re.compile(r"^[a-fA-F0-9]{16,64}$")


class BlockValidationError(ValueError):
    """Raised when a block tree or property value fails validation."""

    def __init__(
        self, message: str, *, field: str = "blocks", block_id: str = "", prop: str = ""
    ) -> None:
        super().__init__(message)
        self.field = field
        self.block_id = block_id
        self.prop = prop
        """Dotted path of the refused value, such as ``stars`` or ``items.0.url``."""

    def payload(self) -> dict[str, str]:
        """Return what the editor needs to point at the refused value."""
        return {"error": str(self), "block_id": self.block_id, "prop": self.prop}


def new_block_id() -> str:
    """Generate a short, URL-safe unique identifier for a block."""
    return f"blk_{secrets.token_hex(6)}"


def _segment_slug(raw: str) -> str:
    return strings.slug(raw.replace("_", "-"), allow_unicode=True)


def normalize_slug(raw: str) -> str:
    """Turn arbitrary text into a clean lowercase slug (preserving nested path segments).

    Letters of every script are kept, see ``karu.strings.slug(allow_unicode=True)``.
    """
    trimmed = raw.strip()
    if "/" in trimmed and " /" not in trimmed and "/ " not in trimmed:
        segments = [_segment_slug(part).strip("-") for part in trimmed.split("/") if part.strip()]
        cleaned = "/".join(seg for seg in segments if seg)
        return cleaned[:160].strip("-/")
    return _segment_slug(raw)[:160].strip("-")


def is_valid_slug(slug: str) -> bool:
    """Return whether ``slug`` is a safe single- or multi-segment page slug."""
    if not slug or len(slug) > 160:
        return False
    segments = slug.split("/")
    if len(segments) > MAX_SLUG_SEGMENTS:
        return False
    if segments[0] in _RESERVED_SLUG_PREFIXES:
        return False
    return all(seg and seg == strings.slug(seg, allow_unicode=True) for seg in segments)


def normalize_locale(raw: str | None, *, default: str = "en") -> str:
    """Normalize a locale tag (e.g. ``en``, ``es``, ``en-us``)."""
    cleaned = (raw or "").strip().lower().replace("_", "-")
    if not cleaned:
        return default
    return cleaned[:16]


def is_valid_locale(locale: str) -> bool:
    """Return whether ``locale`` is a safe BCP-47-style lowercase tag."""
    return bool(locale and len(locale) <= 16 and _LOCALE_VALID.fullmatch(locale))


def payload_locale(payload: Mapping[str, Any]) -> str | None:
    """Return the valid ``locale`` sent with an editor request, if any."""
    locale = normalize_locale(str(payload.get("locale") or ""), default="")
    return locale if is_valid_locale(locale) else None


def safe_url(value: str) -> str | None:
    """Return ``value`` if it is a safe link/image URL, or ``None`` if rejected.

    Allows empty strings, single-slash relative paths (not ``//`` or ``/\\``), fragment anchors,
    and ``http://``, ``https://``, or ``mailto:`` URLs. Rejects control characters, backslashes
    in relative paths, and dangerous schemes like ``javascript:`` or ``data:``.
    """
    trimmed = value.strip()
    if not trimmed:
        return ""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in trimmed):
        return None
    if trimmed.startswith(("//", "/\\")):
        return None
    if trimmed.startswith("/"):
        if "\\" in trimmed:
            return None
        return trimmed
    if trimmed.startswith("#"):
        return trimmed
    try:
        parsed = urlsplit(trimmed)
    except ValueError:  # such as an address in brackets that isn't one
        return None
    if parsed.scheme.lower() in _SAFE_SCHEMES:
        return trimmed
    return None


_PLAYER_HOSTS = {
    "youtube.com": "www.youtube-nocookie.com",
    "www.youtube.com": "www.youtube-nocookie.com",
    "youtu.be": "www.youtube-nocookie.com",
    "vimeo.com": "player.vimeo.com",
    "loom.com": "www.loom.com",
}


def player_hosts(allowed_embed_hosts: Sequence[str]) -> set[str]:
    """Return the hosts that frames of links to ``allowed_embed_hosts`` load from."""
    hosts = {host.strip().lower() for host in allowed_embed_hosts}
    return hosts | {_PLAYER_HOSTS[host] for host in hosts if host in _PLAYER_HOSTS}


def video_source_info(
    raw_url: str,
    allowed_embed_hosts: Sequence[str],
) -> dict[str, str] | None:
    """Resolve a video URL into ``{"kind": "embed"|"file", "src": ...}``, or ``None``.

    Converts YouTube, Vimeo, and Loom share links into privacy-enhanced iframe embed URLs
    and accepts direct MP4/WebM/Ogg URLs. Rejects arbitrary iframe hosts.
    """
    checked = safe_url(raw_url)
    if not checked:
        return None
    parsed = urlsplit(checked)
    path_lower = parsed.path.lower()
    if path_lower.endswith(_DIRECT_VIDEO_EXTS) and (
        checked.startswith("/") or parsed.scheme.lower() in ("http", "https")
    ):
        return {"kind": "file", "src": checked}

    if parsed.scheme.lower() != "https":
        return None
    host = (parsed.hostname or "").lower()
    allowed = {h.lower() for h in allowed_embed_hosts}
    if host not in allowed:
        return None

    # YouTube watch / share / shorts / embed -> youtube-nocookie embed
    if host in ("youtube.com", "www.youtube.com", "www.youtube-nocookie.com", "youtu.be"):
        video_id = ""
        if host == "youtu.be":
            video_id = parsed.path.strip("/").split("/")[0]
        elif parsed.path.startswith(("/embed/", "/shorts/")):
            parts = [p for p in parsed.path.split("/") if p]
            video_id = parts[1] if len(parts) >= 2 else ""
        else:
            for pair in parsed.query.split("&"):
                key, _, val = pair.partition("=")
                if key == "v":
                    video_id = val
                    break
        if _YOUTUBE_ID_RE.fullmatch(video_id):
            return {"kind": "embed", "src": f"https://www.youtube-nocookie.com/embed/{video_id}"}
        return None

    # Vimeo share / player
    if host in ("vimeo.com", "player.vimeo.com"):
        parts = [p for p in parsed.path.split("/") if p]
        vid = parts[-1] if parts else ""
        if _VIMEO_ID_RE.fullmatch(vid):
            return {"kind": "embed", "src": f"https://player.vimeo.com/video/{vid}"}
        return None

    # Loom share / embed
    if host in ("loom.com", "www.loom.com"):
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in ("share", "embed") and _LOOM_ID_RE.fullmatch(parts[1]):
            return {"kind": "embed", "src": f"https://www.loom.com/embed/{parts[1]}"}
        return None

    # Custom allowlisted embed host: pass through validated https URL
    return {"kind": "embed", "src": checked}


def default_block(component: Component, *, block_id: str | None = None) -> dict[str, Any]:
    """Create a new canonical block dict populated with the component's default props and slots."""
    return {
        "id": block_id or new_block_id(),
        "type": component.type,
        "props": component.default_props(),
        "slots": component.default_slots(),
    }


def filter_known_blocks(
    raw_blocks: Sequence[Any],
    registry: ComponentRegistry,
    *,
    _depth: int = 0,
) -> list[dict[str, Any]]:
    """Recursively keep only blocks (and nested slot children) registered in ``registry``."""
    if _depth > MAX_NESTING_DEPTH:
        return []
    kept: list[dict[str, Any]] = []
    for item in raw_blocks:
        if not isinstance(item, Mapping):
            continue
        block_type = item.get("type")
        if not isinstance(block_type, str) or not registry.has(block_type):
            continue
        cleaned: dict[str, Any] = dict(item)
        raw_slots = item.get("slots")
        if isinstance(raw_slots, Mapping):
            cleaned["slots"] = {
                str(slot_name): filter_known_blocks(children, registry, _depth=_depth + 1)
                for slot_name, children in raw_slots.items()
                if isinstance(children, (list, tuple))
            }
        kept.append(cleaned)
    return kept


def validate_blocks(
    raw_blocks: Any,  # noqa: ANN401 - untrusted JSON input
    registry: ComponentRegistry,
    *,
    issues: list[BlockValidationError] | None = None,
) -> list[dict[str, Any]]:
    """Validate and canonicalize an entire tree of page blocks.

    With ``issues``, a refused property value is added to it and replaced by the property's
    default, so the rest of the tree can still be drawn. A broken tree always raises.
    """
    if not isinstance(raw_blocks, list):
        raise BlockValidationError("Blocks must be a list.")
    state = _WalkState(issues)
    return [_validate_block_node(item, registry, depth=0, state=state) for item in raw_blocks]


def validate_block(
    raw_block: Any,  # noqa: ANN401 - untrusted JSON input
    registry: ComponentRegistry,
    *,
    issues: list[BlockValidationError] | None = None,
) -> dict[str, Any]:
    """Validate and canonicalize a single block (including any nested slot children)."""
    state = _WalkState(issues)
    return _validate_block_node(raw_block, registry, depth=0, state=state)


class _WalkState:
    __slots__ = ("count", "issues", "seen_ids")

    def __init__(self, issues: list[BlockValidationError] | None = None) -> None:
        self.issues = issues
        self.count = 0
        self.seen_ids: set[str] = set()


def _validate_block_node(
    raw: Any,  # noqa: ANN401
    registry: ComponentRegistry,
    *,
    depth: int,
    state: _WalkState,
) -> dict[str, Any]:
    if depth > MAX_NESTING_DEPTH:
        raise BlockValidationError(
            f"Blocks cannot be nested more than {MAX_NESTING_DEPTH} levels deep."
        )
    if not isinstance(raw, Mapping):
        raise BlockValidationError("Each block must be an object.")
    state.count += 1
    if state.count > MAX_BLOCKS_PER_PAGE:
        raise BlockValidationError(f"A page can have at most {MAX_BLOCKS_PER_PAGE} blocks.")

    raw_type = raw.get("type")
    if not isinstance(raw_type, str) or not raw_type:
        raise BlockValidationError("Each block must specify a string 'type'.")
    component = registry.get(raw_type)
    if component is None:
        raise BlockValidationError(f"Unknown component type {raw_type!r}.")

    raw_id = raw.get("id")
    if isinstance(raw_id, str) and _BLOCK_ID.fullmatch(raw_id) and raw_id not in state.seen_ids:
        block_id = raw_id
    else:
        block_id = new_block_id()
    state.seen_ids.add(block_id)

    raw_props = raw.get("props", {})
    if raw_props is None:
        raw_props = {}
    if not isinstance(raw_props, Mapping):
        raise BlockValidationError(f"Props for block {component.label!r} must be an object.")
    props = _validate_props(
        component.props, raw_props, component.label, block_id=block_id, issues=state.issues
    )

    slots: dict[str, list[dict[str, Any]]] = {}
    if component.slots:
        raw_slots = raw.get("slots", {})
        if raw_slots is None:
            raw_slots = {}
        if not isinstance(raw_slots, Mapping):
            raise BlockValidationError(f"Slots for block {component.label!r} must be an object.")
        for slot in component.slots:
            children = raw_slots.get(slot.name, [])
            if children is None:
                children = []
            if not isinstance(children, list):
                raise BlockValidationError(
                    f"Slot {slot.label!r} on {component.label!r} must be a list of blocks."
                )
            slots[slot.name] = [
                _validate_block_node(child, registry, depth=depth + 1, state=state)
                for child in children
            ]

    return {"id": block_id, "type": component.type, "props": props, "slots": slots}


def _validate_props(
    schema: tuple[Prop, ...],
    raw: Mapping[str, Any],
    context: str,
    *,
    block_id: str = "",
    path: str = "",
    issues: list[BlockValidationError] | None = None,
) -> dict[str, Any]:
    validated: dict[str, Any] = {}
    for prop in schema:
        value = raw[prop.name] if prop.name in raw else prop.default_value()
        where = f"{path}{prop.name}"
        try:
            if prop.kind == "items":
                validated[prop.name] = _validate_items(
                    prop, value, context, block_id=block_id, path=where, issues=issues
                )
            else:
                validated[prop.name] = validate_prop_value(prop, value, context)
        except BlockValidationError as exc:
            # An item inside this list already says where it is.
            if exc.block_id:
                problem = exc
            else:
                problem = BlockValidationError(str(exc), block_id=block_id, prop=where)
            if issues is None:
                if problem is exc:
                    raise
                raise problem from exc
            issues.append(problem)
            validated[prop.name] = prop.default_value()
    return validated


def validate_prop_value(prop: Prop, value: Any, context: str) -> Any:  # noqa: ANN401
    """Validate and coerce one property value against its ``Prop`` definition."""
    if prop.kind in ("text", "textarea", "richtext"):
        text = "" if value is None else str(value)
        if prop.required and not text.strip():
            raise BlockValidationError(f"{prop.label} on {context!r} is required.")
        if len(text) > prop.max_length:
            raise BlockValidationError(
                f"{prop.label} on {context!r} exceeds {prop.max_length} characters."
            )
        return text

    if prop.kind in ("url", "image"):
        raw_url = "" if value is None else str(value)
        if len(raw_url) > prop.max_length:
            raise BlockValidationError(f"{prop.label} on {context!r} is too long.")
        checked = safe_url(raw_url)
        if checked is None:
            raise BlockValidationError(
                f"{prop.label} on {context!r} must be a valid http(s), mailto, or relative URL."
            )
        if prop.required and not checked:
            raise BlockValidationError(f"{prop.label} on {context!r} is required.")
        return checked

    if prop.kind == "select":
        choice = str(prop.default) if value is None else str(value)
        if choice not in prop.option_values:
            raise BlockValidationError(
                f"Invalid choice {choice!r} for {prop.label} on {context!r}."
            )
        return choice

    if prop.kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    if prop.kind == "number":
        return _validate_number(prop, value, context)

    if prop.kind == "color":
        raw_color = str(prop.default) if value is None else str(value).strip()
        if not raw_color:
            if prop.required:
                raise BlockValidationError(f"{prop.label} on {context!r} is required.")
            return ""
        if not _HEX_COLOR.fullmatch(raw_color):
            raise BlockValidationError(
                f"{prop.label} on {context!r} must be a hex color like #1f5fbf."
            )
        return raw_color.lower()

    if prop.kind == "items":
        return _validate_items(prop, value, context)

    raise BlockValidationError(f"Unsupported prop kind {prop.kind!r}.")


_COMMAS = re.compile("[,\u060c\u3001\uff0c]")  # Latin, Arabic and East Asian commas


def split_choices(raw: str) -> list[str]:
    """Split a typed list, such as a dropdown's choices, at commas of any script."""
    return [part.strip() for part in _COMMAS.split(raw) if part.strip()]


def sanitize_props(component: Component, raw_props: Any) -> dict[str, Any]:  # noqa: ANN401
    """Return the values that a block shows: each invalid or absent one is its default.

    The texts of a default are in the current language.
    """
    if not isinstance(raw_props, Mapping):
        return component.default_props(_)
    cleaned: dict[str, Any] = {}
    for prop in component.props:
        if prop.name in raw_props:
            value = raw_props[prop.name]
            if prop.kind == "items":
                value = _with_item_defaults(prop, value)
            try:
                cleaned[prop.name] = validate_prop_value(prop, value, component.type)
                continue
            except BlockValidationError:
                pass
        cleaned[prop.name] = prop.default_value(_)
    return cleaned


def _with_item_defaults(prop: Prop, value: Any) -> Any:  # noqa: ANN401
    """Return ``value`` with what each item of the list lacks, in the current language."""
    if not isinstance(value, (list, tuple)):
        return value
    return [
        {sub.name: sub.default_value(_) for sub in prop.item_fields} | dict(item)
        if isinstance(item, Mapping)
        else item
        for item in value
    ]


def _validate_number(prop: Prop, value: Any, context: str) -> int | float:  # noqa: ANN401
    if isinstance(value, bool):
        raise BlockValidationError(f"{prop.label} on {context!r} must be a number.")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise BlockValidationError(f"{prop.label} on {context!r} must be a number.") from exc
    if not math.isfinite(numeric):
        raise BlockValidationError(f"{prop.label} on {context!r} must be a finite number.")
    if prop.min_value is not None and numeric < prop.min_value:
        raise BlockValidationError(
            f"{prop.label} on {context!r} must be at least {prop.min_value}."
        )
    if prop.max_value is not None and numeric > prop.max_value:
        raise BlockValidationError(f"{prop.label} on {context!r} must be at most {prop.max_value}.")
    return int(numeric) if numeric.is_integer() else numeric


def _validate_items(
    prop: Prop,
    value: Any,  # noqa: ANN401
    context: str,
    *,
    block_id: str = "",
    path: str = "",
    issues: list[BlockValidationError] | None = None,
) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise BlockValidationError(f"{prop.label} on {context!r} must be a list.")
    if len(value) > MAX_ITEMS_PER_PROP:
        raise BlockValidationError(
            f"{prop.label} on {context!r} can have at most {MAX_ITEMS_PER_PROP} items."
        )
    items: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, Mapping):
            raise BlockValidationError(
                f"Each item in {prop.label} on {context!r} must be an object."
            )
        items.append(
            _validate_props(
                prop.item_fields,
                item,
                f"{context}.{prop.name}",
                block_id=block_id,
                path=f"{path}.{index}.",
                issues=issues,
            )
        )
    return items


def references_section(blocks: list[dict[str, Any]], target: str) -> bool:
    """Return whether ``blocks`` show the synced section ``target``."""
    for block in blocks:
        if block.get("type") == "synced-block":
            ref = normalize_slug(str(block.get("props", {}).get("synced_slug", "")))
            if ref == target:
                return True
        for children in (block.get("slots") or {}).values():
            if isinstance(children, list) and references_section(children, target):
                return True
    return False
