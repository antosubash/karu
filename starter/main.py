"""CLI entrypoint for the Karu starter application."""

from __future__ import annotations

import karu
from app.bootstrap import create_options

if __name__ == "__main__":
    raise SystemExit(karu.run(create_options()))
