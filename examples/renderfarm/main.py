"""CLI / server entrypoint: ``python main.py serve|queue:work|migrate|renderfarm:*``."""

from __future__ import annotations

import sys
from pathlib import Path

import karu

sys.path.insert(0, str(Path(__file__).resolve().parent))

from renderfarm.bootstrap import create_options

if __name__ == "__main__":
    raise SystemExit(karu.run(create_options()))
