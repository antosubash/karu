"""CLI entrypoint: ``python main.py serve --port=8101`` / ``queue:work`` / ``schedule:run`` ..."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import karu
from auction.bootstrap import create_options

if __name__ == "__main__":
    raise SystemExit(karu.run(create_options()))
