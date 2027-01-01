"""Tests for the contrast of the default theme and the warning about hard-to-read brands."""

from __future__ import annotations

import re
from dataclasses import fields
from typing import Any

import pytest

from karu import App, Brand, Options
from karu._boot_frontend import warn_weak_colors
from karu.brand import (
    ColorPair,
    ThemeTokens,
    contrast_problems,
    contrast_ratio,
    render_theme_css,
)
from karu.config import Env
from karu.docs import read_doc

type Oklab = tuple[float, float, float]

_NOT_COLORS = {"radius", "font_sans", "font_mono", "color_scheme"}


class _Logger:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def warning(self, event: str, *, detail: str) -> None:
        self.events.append((event, detail))


def _oklab(color: str) -> Oklab:
    channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    long = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    medium = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    short = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (
        0.2104542553 * long + 0.7936177850 * medium - 0.0040720468 * short,
        1.9779984951 * long - 2.4285922050 * medium + 0.4505937099 * short,
        0.0259040371 * long + 0.7827717662 * medium - 0.8086757660 * short,
    )


def _hex(color: Oklab) -> str:
    lightness, a, b = color
    long = (lightness + 0.3963377774 * a + 0.2158037573 * b) ** 3
    medium = (lightness - 0.1055613458 * a - 0.0638541728 * b) ** 3
    short = (lightness - 0.0894841775 * a - 1.2914855480 * b) ** 3
    linear = (
        4.0767416621 * long - 3.3077115913 * medium + 0.2309699292 * short,
        -1.2684380046 * long + 2.6097574011 * medium - 0.3413193965 * short,
        -0.0041960863 * long - 0.7034186147 * medium + 1.7076147010 * short,
    )
    channels = (
        c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055
        for c in (min(1.0, max(0.0, c)) for c in linear)
    )
    return "#" + "".join(f"{round(c * 255):02x}" for c in channels)


def _shown(css: str, name: str, mode: str) -> str:
    """What a browser shows for a property of the default stylesheet, as a hex color."""
    found = re.search(rf"--karu-{name}: (.+);", css)
    assert found is not None, name
    value = found[1]
    if pair := re.fullmatch(r"light-dark\((#\w+), (#\w+)\)", value):
        return pair[1] if mode == "light" else pair[2]
    if alias := re.fullmatch(r"var\(--karu-([\w-]+)\)", value):
        return _shown(css, alias[1], mode)
    mix = re.fullmatch(
        r"color-mix\(in oklab, var\(--karu-([\w-]+)\) (\d+)%, var\(--karu-([\w-]+)\)\)", value
    )
    assert mix is not None, value
    share = int(mix[2]) / 100
    first, second = (_oklab(_shown(css, mix[i], mode)) for i in (1, 3))
    mixed = [share * x + (1 - share) * y for x, y in zip(first, second, strict=True)]
    return _hex((mixed[0], mixed[1], mixed[2]))


def _app(env: dict[str, str], tokens: ThemeTokens) -> tuple[App, _Logger]:
    app = App(Options(env=Env(env), brand=Brand(tokens=tokens)))
    logger: Any = _Logger()
    app.logger = logger
    return app, logger


def test_contrast_ratio() -> None:
    assert contrast_ratio("#000", "#ffffff") == pytest.approx(21)
    assert contrast_ratio("#ffffff", "#000") == pytest.approx(21)
    assert contrast_ratio("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)
    with pytest.raises(ValueError, match="#rgb"):
        contrast_ratio("red", "#ffffff")


def test_the_default_theme_has_no_contrast_problems() -> None:
    assert contrast_problems(ThemeTokens()) == []


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize(
    ("front", "back", "lowest"),
    [
        ("field-border", "surface", 3.0),
        ("field-border", "bg", 3.0),
        ("focus", "bg", 3.0),
        ("focus", "surface", 3.0),
        ("accent", "accent-surface", 4.5),
        ("ink-muted", "accent-surface", 4.5),
        ("on-accent", "accent-hover", 4.5),
    ],
)
def test_the_calculated_colors_of_the_default_theme_are_readable(
    front: str, back: str, lowest: float, mode: str
) -> None:
    css = render_theme_css(ThemeTokens()).decode()
    assert contrast_ratio(_shown(css, front, mode), _shown(css, back, mode)) >= lowest


def test_one_accent_for_both_modes_is_reported_for_the_mode_it_fails_in() -> None:
    problems = contrast_problems(ThemeTokens(accent="#1d4ed8"))
    assert any("accent (#1d4ed8) on bg" in p and "dark mode" in p for p in problems)
    assert not any("light mode" in p for p in problems)
    assert contrast_problems(ThemeTokens(accent="#1d4ed8", color_scheme="light")) == []


def test_colors_that_only_a_browser_can_work_out_are_skipped() -> None:
    assert contrast_problems(ThemeTokens(accent="oklch(0.9 0.1 200)", ink="white")) == []


def test_calculated_tokens_can_be_set() -> None:
    tokens = ThemeTokens(field_border="#eeeeee", accent_surface=ColorPair("#e0f0f4", "#10262c"))
    css = render_theme_css(tokens).decode()
    assert "--karu-field-border: #eeeeee;" in css
    assert "--karu-accent-surface: light-dark(#e0f0f4, #10262c);" in css
    assert any(p.startswith("field_border (#eeeeee)") for p in contrast_problems(tokens))
    with pytest.raises(ValueError):
        ThemeTokens(field_border="red; color: blue")


async def test_a_weak_brand_color_is_logged_when_serving_in_debug_mode() -> None:
    weak = ThemeTokens(accent=ColorPair("#facc15", "#6fc9dc"))
    app, logger = _app({"APP_ENV": "local", "APP_DEBUG": "true"}, weak)
    await app._serve_startup()
    await app.close()
    [detail] = [detail for event, detail in logger.events if event == "brand.low_contrast"]
    assert "on_accent (#ffffff) on accent (#facc15)" in detail


@pytest.mark.parametrize(
    "env",
    [{"APP_ENV": "testing", "APP_DEBUG": "true"}, {"APP_ENV": "local", "APP_DEBUG": "false"}],
)
def test_a_weak_brand_color_is_quiet_in_tests_and_without_debug(env: dict[str, str]) -> None:
    app, logger = _app(env, ThemeTokens(accent="#facc15"))
    warn_weak_colors(app)
    assert logger.events == []


@pytest.mark.docs
def test_the_example_brands_in_the_guide_are_easy_to_read() -> None:
    blocks = re.findall(r"```python\n(.*?)```", read_doc("theming.md"), re.DOTALL)
    checked = 0
    for block in blocks:
        names: dict[str, Any] = {}
        exec(block, names)  # noqa: S102
        tokens = names["tokens"] if "tokens" in names else names["options"].brand.tokens
        assert contrast_problems(tokens) == []
        checked += 1
    assert checked == 5


@pytest.mark.docs
def test_the_theme_in_the_guide_for_a_theme_is_easy_to_read() -> None:
    first = re.search(r"```python\n(.*?)```", read_doc("custom-theme.md"), re.DOTALL)
    assert first is not None
    names: dict[str, Any] = {}
    exec(first[1], names)  # noqa: S102
    assert contrast_problems(names["THEME"]) == []


@pytest.mark.docs
def test_the_guide_names_every_color_token() -> None:
    guide = read_doc("theming.md")
    colors = [f.name for f in fields(ThemeTokens) if f.name not in _NOT_COLORS]
    assert [name for name in colors if f"`{name}`" not in guide] == []
