"""Deterministic pseudo-render kernel; also runnable as a subprocess (``python -m``).

Kept stdlib-only so each frame can be rendered by a cheap child process driven through
``karu.process``.
"""

from __future__ import annotations

import hashlib
import sys
import time

WIDTH = 8
HEIGHT = 4


def frame_text(render_id: int, number: int) -> str:
    """Return the deterministic ASCII 'pixels' of one frame."""
    rows: list[str] = []
    for y in range(HEIGHT):
        cells = []
        for x in range(WIDTH):
            digest = hashlib.sha256(f"{render_id}:{number}:{x}:{y}".encode()).digest()
            cells.append(f"{digest[0]:02x}")
        rows.append(" ".join(cells))
    return f"FRAME {number}\n" + "\n".join(rows) + "\n"


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def main(argv: list[str]) -> int:
    render_id, number, millis = int(argv[0]), int(argv[1]), int(argv[2])
    time.sleep(max(0, millis) / 1000.0)
    sys.stdout.write(frame_text(render_id, number))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
