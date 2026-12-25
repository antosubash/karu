"""What the panel leaves out of texts about the running app."""

from __future__ import annotations

import json
from typing import Any

from karu import require_app
from karu.log import scrub_value


def without_secrets(value: Any) -> Any:  # noqa: ANN401 - whatever the app was given
    """Leave out what the app's log leaves out."""
    return scrub_value(value, extra_secret_keys=require_app("karu_admin").options.log_secret_keys)


def json_without_secrets(value: Any) -> str:  # noqa: ANN401 - whatever the app was given
    """Return a stored JSON value for people to read."""
    return json.dumps(without_secrets(value), indent=2, ensure_ascii=False)
