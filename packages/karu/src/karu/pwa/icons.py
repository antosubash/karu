"""App icons in the colors of the brand, made from letter images without an image library.

Each image in ``icons/`` is a PNG whose pixels are 16 shades between background and letter. The
colors of those shades are in one small part of the file, the palette, so a new palette is all
that it takes. ``packages/karu/tools/draw_icon_letters.py`` drew the images.
"""

from __future__ import annotations

import hashlib
import struct
import unicodedata
import zlib
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from typing import TYPE_CHECKING, Final

from karu.brand.contrast import hex_color
from karu.brand.models import ThemeTokens

if TYPE_CHECKING:
    from karu.brand.models import Brand

__all__ = ["ICON_SIZES", "DrawnIcons"]

ICON_SIZES: Final = (192, 512)
_SHADES: Final = 16
_SIGNATURE: Final = b"\x89PNG\r\n\x1a\n"

type _RGB = tuple[int, int, int]


def _rgb(color: str) -> _RGB:
    digits = color[1:]
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    return int(digits[:2], 16), int(digits[2:4], 16), int(digits[4:], 16)


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))


def _with_palette(png: bytes, palette: bytes, alpha: bytes = b"") -> bytes:
    """Return ``png`` with other colors, and with ``alpha`` as how solid each of them is."""
    out, at = [_SIGNATURE], len(_SIGNATURE)
    while at < len(png):
        (length,) = struct.unpack_from("!I", png, at)
        kind, end = png[at + 4 : at + 8], at + 12 + length
        if kind == b"PLTE":
            out.append(_chunk(b"PLTE", palette))
            if alpha:
                out.append(_chunk(b"tRNS", alpha))
        elif kind != b"tRNS":
            out.append(png[at:end])
        at = end
    return b"".join(out)


@lru_cache(maxsize=8)
def _letter_image(letter: str, size: int) -> bytes:
    return files("karu.pwa").joinpath("icons", f"{letter}-{size}.png").read_bytes()


def _letter(name: str) -> str:
    """The first letter of ``name`` without its accent, or ``mark`` if there is no image of it."""
    first = unicodedata.normalize("NFKD", name.strip())[:1].upper()
    return first if first.isascii() and first.isalnum() else "mark"


@dataclass(frozen=True, slots=True)
class DrawnIcons:
    """The icons Karu draws for an app that brings none: its first letter on the accent color."""

    letter: str
    background: str
    foreground: str

    @classmethod
    def of(cls, brand: Brand, name: str) -> DrawnIcons:
        # A color such as oklch() can't be put in a PNG here, so both fall back together.
        tokens, default = brand.tokens, ThemeTokens()
        back, front = hex_color(tokens.accent, "light"), hex_color(tokens.on_accent, "light")
        if back is None or front is None:
            back, front = hex_color(default.accent, "light"), hex_color(default.on_accent, "light")
        return cls(_letter(name), back or "#000000", front or "#ffffff")

    @property
    def digest(self) -> str:
        source = f"{self.letter} {self.background} {self.foreground}".encode()
        source += b"".join(_letter_image(self.letter, size) for size in ICON_SIZES)
        return hashlib.sha256(source).hexdigest()[:12]

    def png(self, size: int) -> bytes:
        back, front = _rgb(self.background), _rgb(self.foreground)
        palette = bytes(
            round(b + (f - b) * shade / (_SHADES - 1))
            for shade in range(_SHADES)
            for b, f in zip(back, front, strict=True)
        )
        return _with_palette(_letter_image(self.letter, size), palette)

    def silhouette(self, size: int) -> bytes:
        """Only the letter, in white: Android tints it for themed icons and the status bar."""
        alpha = bytes(shade * 255 // (_SHADES - 1) for shade in range(_SHADES))
        return _with_palette(_letter_image(self.letter, size), b"\xff" * 3 * _SHADES, alpha)
