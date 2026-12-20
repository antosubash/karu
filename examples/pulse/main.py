"""CLI entrypoint for the Pulse metrics hub (``python main.py serve``, ``queue:work`` ...)."""

from __future__ import annotations

import karu
from pulse.bootstrap import create_options

if __name__ == "__main__":
    raise SystemExit(karu.run(create_options()))
