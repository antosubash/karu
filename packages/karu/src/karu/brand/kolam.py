"""The kolam of an app: loops drawn around a grid of dots, chosen from the app's name.

A kolam is the drawing that welcomes people at the door of many Tamil homes. Pages use it as a
CSS mask, ``var(--karu-kolam)``, so it takes the color of the page it is on.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

    from karu.web.response import Response

__all__ = ["KOLAM_PATH", "Kolam", "kolam_svg"]

KOLAM_PATH = "/_karu/kolam.svg"

type _Dot = tuple[int, int]
type _Link = frozenset[_Dot]

_SIZE = 4  # dots from the middle to each corner of the diamond
_SCALE = 10  # half the distance between two dots, in the units of the drawing
_TURN = 0.62  # how far from its dot a line turns back, where no link continues it
_SIDES: tuple[_Dot, ...] = ((1, 0), (0, 1), (-1, 0), (0, -1))
_TRIES = 32


def _dots() -> list[_Dot]:
    span = range(-_SIZE, _SIZE + 1)
    return [(x, y) for x in span for y in span if abs(x) + abs(y) <= _SIZE]


def _next_to(dot: _Dot, side: int) -> _Dot:
    return dot[0] + _SIDES[side][0], dot[1] + _SIDES[side][1]


def _mirrored(link: _Link) -> frozenset[_Link]:
    """``link`` and all links that a drawing that mirrors both ways has together with it."""
    return frozenset(
        frozenset((sx * x, sy * y) for x, y in link) for sx in (1, -1) for sy in (1, -1)
    )


def _is_connected(dots: list[_Dot], links: set[_Link]) -> bool:
    seen: set[_Dot] = {(0, 0)}
    todo: list[_Dot] = [(0, 0)]
    while todo:
        dot = todo.pop()
        for side in range(4):
            other = _next_to(dot, side)
            if other not in seen and frozenset((dot, other)) in links:
                seen.add(other)
                todo.append(other)
    return len(seen) == len(dots)


def _choose_links(name: str, dots: list[_Dot]) -> set[_Link]:
    """Leave out some of the links between the dots, always the same ones for a name."""
    inside = set(dots)
    groups = sorted(
        {
            _mirrored(frozenset((dot, _next_to(dot, side))))
            for dot in dots
            for side in (0, 1)
            if _next_to(dot, side) in inside
        },
        key=lambda group: sorted(sorted(link) for link in group),
    )
    for attempt in range(_TRIES):
        digest = hashlib.sha256(f"{attempt}:{name}".encode()).digest()
        kept = [group for group, byte in zip(groups, digest, strict=False) if byte < 190]
        links = set[_Link]().union(*kept)
        if len(kept) < len(groups) and _is_connected(dots, links):
            return links
    return set[_Link]().union(*groups)


def _quarter(dot: _Dot, side: int, links: set[_Link]) -> str:
    """The line around one quarter of ``dot``, from ``side`` to the side after it."""
    after = (side + 1) % 4
    (ax, ay), (bx, by) = _SIDES[side], _SIDES[after]
    linked = [frozenset((dot, _next_to(dot, each))) in links for each in (side, after)]
    reach = [1.0 if each else _TURN for each in linked]
    # Lines cross halfway between linked dots at 45 degrees, and turn back at right angles.
    slant = ((bx - ax) * 0.5**0.5, (by - ay) * 0.5**0.5)
    leave = slant if linked[0] else (float(bx), float(by))
    arrive = slant if linked[1] else (float(-ax), float(-ay))
    pull = 0.3 if all(linked) else 0.44 if any(linked) else _TURN * 0.56
    x, y = dot[0] * 2, dot[1] * 2
    start = (x + ax * reach[0], y + ay * reach[0])
    end = (x + bx * reach[1], y + by * reach[1])
    points = (
        start,
        (start[0] + leave[0] * pull, start[1] + leave[1] * pull),
        (end[0] - arrive[0] * pull, end[1] - arrive[1] * pull),
        end,
    )
    first, *rest = (f"{round(px * _SCALE)} {round(py * _SCALE)}" for px, py in points)
    return f"M{first}C{' '.join(rest)}"


def _lines(name: str) -> Iterator[str]:
    dots = _dots()
    links = _choose_links(name, dots)
    for dot in dots:
        for side in range(4):
            yield _quarter(dot, side, links)


def kolam_svg(name: str) -> str:
    """Draw the kolam of ``name``. The same name always gives the same drawing."""
    edge = (2 * _SIZE + 1) * _SCALE
    spots = "".join(f"M{x * 2 * _SCALE} {y * 2 * _SCALE}h0" for x, y in _dots())
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-edge} {-edge} {2 * edge} {2 * edge}" '
        'fill="none" stroke="#000" stroke-width="1.5" stroke-linecap="round">'
        f'<path d="{"".join(_lines(name))}"/>'
        f'<path d="{spots}" stroke-width="3" opacity=".75"/></svg>'
    )


@dataclass(frozen=True, slots=True)
class Kolam:
    """The drawing of one app, ready to serve."""

    body: bytes
    digest: str

    @classmethod
    def for_name(cls, name: str) -> Kolam:
        body = kolam_svg(name).encode()
        return cls(body=body, digest=hashlib.sha256(body).hexdigest()[:12])

    @property
    def url(self) -> str:
        return f"{KOLAM_PATH}?v={self.digest}"

    def serve_response(self, *, version: str = "") -> Response:
        """Return the drawing, to keep for good when ``version`` matches the digest."""
        from karu.brand.css import hashed_response

        return hashed_response(self.body, "image/svg+xml", is_current=version == self.digest)
