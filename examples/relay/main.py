"""Relay CLI entrypoint: ``python main.py serve --port=8501`` (one process per node)."""

from __future__ import annotations

import karu
from relay.bootstrap import create_options

if __name__ == "__main__":
    raise SystemExit(karu.run(create_options()))
