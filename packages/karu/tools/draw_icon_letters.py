# /// script
# requires-python = ">=3.12"
# dependencies = ["pillow>=11"]
# ///
"""Draw the letter images in src/karu/pwa/icons, from which Karu makes an app's icons.

They are gray PNGs with a palette of 16 shades. ``karu.pwa.icons`` swaps the palette for the
colors of the brand. Run it again only to change the drawings:

    uv run packages/karu/tools/draw_icon_letters.py path/to/Inter-Bold.otf

Inter is licensed under the SIL Open Font License, which allows using what it draws.
"""

from __future__ import annotations

import string
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

TARGET = Path(__file__).parents[1] / "src" / "karu" / "pwa" / "icons"
SIZES = (192, 512)
SHADES = 16


def _save(image: Image.Image, name: str) -> None:
    for size in SIZES:
        small = image.resize((size, size), Image.Resampling.LANCZOS)
        shades = small.point([round(value * (SHADES - 1) / 255) for value in range(256)])
        indexed = Image.frombytes("P", shades.size, shades.tobytes())
        indexed.putpalette([level * 17 for level in range(SHADES) for _ in range(3)])
        indexed.save(TARGET / f"{name}-{size}.png", bits=4, optimize=True)


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    font = ImageFont.truetype(sys.argv[1], 1100)
    for letter in string.ascii_uppercase + string.digits:
        image = Image.new("L", (2048, 2048), 0)
        # Inside the middle 80 percent, which every launcher shows, whatever its shape.
        ImageDraw.Draw(image).text((1024, 1024), letter, fill=255, font=font, anchor="mm")
        box = image.getbbox()
        centered = Image.new("L", image.size, 0)
        centered.paste(
            image.crop(box), ((2048 - box[2] + box[0]) // 2, (2048 - box[3] + box[1]) // 2)
        )
        _save(centered, letter)
    mark = Image.new("L", (2048, 2048), 0)
    ImageDraw.Draw(mark).ellipse((624, 624, 1424, 1424), outline=255, width=210)
    _save(mark, "mark")


if __name__ == "__main__":
    main()
