"""The frontmatter of a Markdown file: TOML, or a subset of YAML."""

from __future__ import annotations

import tomllib
from typing import Any


def _without_nul(value: Any) -> Any:  # noqa: ANN401 - any TOML value
    """Return ``value`` without NUL characters, which TOML can escape and PostgreSQL refuses."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_without_nul(key): _without_nul(item) for key, item in value.items()}
    return [_without_nul(item) for item in value] if isinstance(value, list) else value


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Parse ``---`` (YAML subset) or ``+++`` (TOML) frontmatter from a Markdown document."""
    text = raw.replace("\r\n", "\n").replace("\x00", "")
    for delim, is_toml in (("+++", True), ("---", False)):
        prefix = f"{delim}\n"
        if not text.startswith(prefix):
            continue
        end = text.find(f"\n{delim}\n", len(prefix))
        if end != -1:
            block, rest = text[len(prefix) : end], text[end + len(delim) + 2 :].lstrip("\n")
        elif text.endswith(f"\n{delim}"):
            block, rest = text[len(prefix) : -len(delim) - 1], ""
        else:
            continue
        meta = _without_nul(tomllib.loads(block)) if is_toml else _parse_simple_yaml(block)
        return meta, rest
    return {}, text


def _parse_yaml_scalar(value: str) -> object:
    val = value.strip()
    if not val:
        return ""
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    lower = val.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "none", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",") if item.strip()]
    return val


def _parse_simple_yaml(block: str) -> dict[str, Any]:
    """Parse a clean YAML frontmatter subset (scalars, inline/indented lists, nested maps)."""
    result: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in block.split("\n"):
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()
        if indent > 0 and current_key is not None:
            if stripped.startswith("- "):
                existing = result.get(current_key)
                if not isinstance(existing, list):
                    existing = []
                    result[current_key] = existing
                existing.append(_parse_yaml_scalar(stripped[2:]))
                continue
            if ":" in stripped:
                sub_k, _, sub_v = stripped.partition(":")
                existing = result.get(current_key)
                if not isinstance(existing, dict):
                    existing = {}
                    result[current_key] = existing
                existing[sub_k.strip()] = _parse_yaml_scalar(sub_v)
                continue
        if ":" in stripped:
            key, _, val = stripped.partition(":")
            clean_key = key.strip()
            clean_val = val.strip()
            current_key = clean_key
            result[clean_key] = _parse_yaml_scalar(clean_val) if clean_val else {}
    return result
