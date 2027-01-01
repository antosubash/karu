"""What only a browser can work out of the theme: the deep accent and the kolam as a mask."""

from __future__ import annotations

from typing import Any

import pytest
from browser_helpers import HEX_COLORS

from karu.brand import ColorPair, ThemeTokens, contrast_ratio, kolam_svg, render_theme_css

_PAGE = """<!doctype html><html><head><style>{css}
  #deep {{ background: var(--karu-accent-deep); color: var(--karu-on-accent-deep); }}
  .kolam {{ width: 200px; aspect-ratio: 1; background: #ffffff;
    mask: var(--karu-kolam, linear-gradient(#0000, #0000)) center / contain no-repeat; }}
</style></head><body style="margin: 0; background: #000"><div class="kolam"></div>
<p id="deep">Welcome</p></body></html>"""

_PAINTED = """async source => {
  const image = new Image();
  image.src = source;
  await image.decode();
  const canvas = document.createElement("canvas");
  canvas.width = image.width;
  canvas.height = image.height;
  const context = canvas.getContext("2d");
  context.drawImage(image, 0, 0);
  const pixels = context.getImageData(0, 0, image.width, image.height).data;
  let light = 0;
  for (let at = 0; at < pixels.length; at += 4) light += pixels[at] > 128;
  return light / (pixels.length / 4);
}"""


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize(
    "accent", ["#0b6072", "#facc15", "#ffffff", "#18181b", "#6d28d9", "#0b607233"]
)
async def test_white_text_is_readable_on_the_deep_shade_of_any_accent(
    browser_page: Any, accent: str, mode: str
) -> None:
    page, _, _ = browser_page
    await page.emulate_media(color_scheme=mode)
    css = render_theme_css(ThemeTokens(accent=ColorPair(accent, accent))).decode()
    await page.set_content(_PAGE.format(css=css))
    text, behind = await page.locator("#deep").evaluate(HEX_COLORS, ["color", "backgroundColor"])
    assert contrast_ratio(text, behind) >= 7
    # An accent with transparency gives an opaque shade: "/" comes before the alpha of a color.
    shade = await page.locator("#deep").evaluate("el => getComputedStyle(el).backgroundColor")
    assert "/" not in shade


@pytest.mark.parametrize("with_kolam", [True, False])
async def test_the_kolam_is_drawn_as_a_mask_and_hidden_where_there_is_none(
    browser_page: Any, with_kolam: bool
) -> None:
    import base64

    page, _, _ = browser_page
    await page.route(
        "https://app.test/kolam.svg",
        lambda route: route.fulfill(
            content_type="image/svg+xml",
            body=kolam_svg("Karu"),
            headers={"access-control-allow-origin": "*"},
        ),
    )
    url = "https://app.test/kolam.svg" if with_kolam else ""
    css = render_theme_css(ThemeTokens(), kolam_url=url).decode()
    await page.set_content(_PAGE.format(css=css), wait_until="networkidle")
    shot = base64.b64encode(await page.locator(".kolam").screenshot()).decode()
    painted = await page.evaluate(_PAINTED, f"data:image/png;base64,{shot}")
    assert 0.05 < painted < 0.5 if with_kolam else painted == 0
