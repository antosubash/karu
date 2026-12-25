"""Strict CSS token validation and immutable stylesheet rendering for karu.brand."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from karu.brand.models import ColorValue, ThemeTokens
    from karu.web.response import Response

__all__ = [
    "THEME_CSS_PATH",
    "ThemeStylesheet",
    "render_theme_css",
    "validate_color",
    "validate_color_scheme",
    "validate_font_stack",
    "validate_radius",
]

THEME_CSS_PATH = "/_karu/theme.css"

_VALID_COLOR_SCHEMES = frozenset({"light dark", "light", "dark"})
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SAFE_COLOR_RE = re.compile(r"^[#0-9a-zA-Z(),.%/\s+\-]+$")
_COLOR_FUNC_RE = re.compile(r"([a-zA-Z_-]+)\s*\(")
_ALLOWED_COLOR_FUNCS = frozenset(
    {
        "rgb",
        "rgba",
        "hsl",
        "hsla",
        "hwb",
        "lab",
        "lch",
        "oklab",
        "oklch",
        "color",
        "color-mix",
        "light-dark",
    }
)
_SAFE_RADIUS_RE = re.compile(r"^(?:0|[0-9]+(?:\.[0-9]+)?(?:px|rem|em|%|ch|vw|vh|dvh|vmin|vmax))$")
_SAFE_FONT_RE = re.compile(r'^[0-9a-zA-Z\s,\-_"\'.]+$')
_FORBIDDEN_CSS_SUBSTRINGS = ("/*", "*/", "</", "@", "\\", ";", "{", "}")


def _check_balanced_parens(value: str, field_name: str) -> None:
    depth = 0
    for ch in value:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError(f"Unbalanced parentheses in {field_name}: {value!r}.")
    if depth != 0:
        raise ValueError(f"Unbalanced parentheses in {field_name}: {value!r}.")


def _check_base_css(value: str, field_name: str, *, max_len: int) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{field_name} must be a str, got {type(value).__name__}.")
    if _CTRL_RE.search(value) is not None:
        raise ValueError(f"{field_name} must not contain control characters or newlines.")
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_name} must not be empty.")
    if len(cleaned) > max_len:
        raise ValueError(f"{field_name} exceeds maximum length of {max_len} characters.")
    for bad in _FORBIDDEN_CSS_SUBSTRINGS:
        if bad in cleaned:
            raise ValueError(f"{field_name} contains disallowed CSS syntax {bad!r}: {cleaned!r}.")
    return cleaned


def validate_color(value: str, field_name: str) -> str:
    """Validate a single CSS color token, rejecting CSS injection and non-color functions."""
    cleaned = _check_base_css(value, field_name, max_len=128)
    if _SAFE_COLOR_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Invalid CSS color for {field_name}: {cleaned!r}.")
    _check_balanced_parens(cleaned, field_name)
    for match in _COLOR_FUNC_RE.finditer(cleaned):
        func = match.group(1).lower()
        if func not in _ALLOWED_COLOR_FUNCS:
            raise ValueError(f"Disallowed CSS function {func!r} in {field_name}: {cleaned!r}.")
    return cleaned


def validate_radius(value: str, field_name: str = "radius") -> str:
    """Validate a CSS length used for border-radius."""
    cleaned = _check_base_css(value, field_name, max_len=32)
    if _SAFE_RADIUS_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Invalid CSS length for {field_name}: {cleaned!r}.")
    return cleaned


def _check_balanced_quotes(value: str, field_name: str) -> None:
    in_quote: str | None = None
    for ch in value:
        if ch in ('"', "'"):
            if in_quote is None:
                in_quote = ch
            elif in_quote == ch:
                in_quote = None
    if in_quote is not None:
        raise ValueError(f"Unbalanced quotes in {field_name}: {value!r}.")


def validate_font_stack(value: str, field_name: str) -> str:
    """Validate a CSS font-family stack without allowing CSS breakouts or URLs."""
    cleaned = _check_base_css(value, field_name, max_len=256)
    if _SAFE_FONT_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Invalid CSS font stack for {field_name}: {cleaned!r}.")
    _check_balanced_quotes(cleaned, field_name)
    return cleaned


def validate_color_scheme(value: str) -> str:
    """Validate ``color_scheme`` as one of ``'light dark'``, ``'light'``, or ``'dark'``."""
    if not isinstance(value, str) or value not in _VALID_COLOR_SCHEMES:
        raise ValueError(
            f"Unsupported color_scheme {value!r}. Use one of: 'light dark', 'light', 'dark'."
        )
    return value


# Tokens the stylesheet calculates, so that they follow an app's own colors.
_FIELD_BORDER = "color-mix(in oklab, var(--karu-ink-muted) 72%, var(--karu-surface))"
_ACCENT_SURFACE = "color-mix(in oklab, var(--karu-accent) 11%, var(--karu-surface))"
_ACCENT_HOVER = "color-mix(in oklab, var(--karu-accent) 88%, var(--karu-ink))"


def _css_color(value: ColorValue | None, calculated: str = "") -> str:
    if value is None:
        return calculated
    if isinstance(value, str):
        return value
    return f"light-dark({value.light}, {value.dark})"


def render_theme_css(tokens: ThemeTokens) -> bytes:
    """Render semantic ``--karu-*`` CSS custom properties for ``tokens``."""
    lines = [
        ":root {",
        f"  --karu-color-scheme: {tokens.color_scheme};",
        f"  color-scheme: {tokens.color_scheme};",
        f"  --karu-bg: {_css_color(tokens.bg)};",
        f"  --karu-surface: {_css_color(tokens.surface)};",
        f"  --karu-surface-subtle: {_css_color(tokens.surface_subtle)};",
        f"  --karu-border: {_css_color(tokens.border)};",
        f"  --karu-ink: {_css_color(tokens.ink)};",
        f"  --karu-ink-muted: {_css_color(tokens.ink_muted)};",
        f"  --karu-accent: {_css_color(tokens.accent)};",
        f"  --karu-on-accent: {_css_color(tokens.on_accent)};",
        f"  --karu-danger: {_css_color(tokens.danger)};",
        f"  --karu-danger-surface: {_css_color(tokens.danger_surface)};",
        f"  --karu-on-danger: {_css_color(tokens.on_danger)};",
        f"  --karu-success: {_css_color(tokens.success)};",
        f"  --karu-success-surface: {_css_color(tokens.success_surface)};",
        f"  --karu-warning: {_css_color(tokens.warning)};",
        f"  --karu-warning-surface: {_css_color(tokens.warning_surface)};",
        f"  --karu-field-border: {_css_color(tokens.field_border, _FIELD_BORDER)};",
        f"  --karu-accent-surface: {_css_color(tokens.accent_surface, _ACCENT_SURFACE)};",
        f"  --karu-accent-hover: {_ACCENT_HOVER};",
        "  --karu-focus: var(--karu-accent);",
        f"  --karu-radius: {tokens.radius};",
        f"  --karu-font-sans: {tokens.font_sans};",
        f"  --karu-font-mono: {tokens.font_mono};",
        "}",
        ':root[data-theme="light"] { --karu-color-scheme: light; color-scheme: light; }',
        ':root[data-theme="dark"] { --karu-color-scheme: dark; color-scheme: dark; }',
        "",
    ]
    return "\n".join(lines).encode("utf-8")


@dataclass(frozen=True, slots=True)
class ThemeStylesheet:
    """Pre-rendered, content-hashed CSS stylesheet served with strict cache headers."""

    body: bytes
    digest: str
    path: str = THEME_CSS_PATH
    url: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "url", f"{self.path}?v={self.digest}")

    @classmethod
    def from_tokens(cls, tokens: ThemeTokens, *, path: str = THEME_CSS_PATH) -> ThemeStylesheet:
        body = render_theme_css(tokens)
        digest = hashlib.sha256(body).hexdigest()[:12]
        return cls(body=body, digest=digest, path=path)

    def serve_response(self, *, version: str = "") -> Response:
        """Return an immutable CSS response when ``version`` matches the digest."""
        from starlette.datastructures import MutableHeaders

        from karu.web.response import Response

        cache_control = (
            "public, max-age=31536000, immutable" if version == self.digest else "no-cache"
        )
        return Response(
            body=self.body,
            media_type="text/css; charset=utf-8",
            headers=MutableHeaders(
                {
                    "Cache-Control": cache_control,
                    "X-Content-Type-Options": "nosniff",
                }
            ),
        )
