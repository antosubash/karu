"""Public JSON helpers using Karu's framework encoder.

The same encoder renders ``karu.web.json_response(...)`` responses: it understands models,
dataclasses, ``Decimal`` (as strings), ``datetime``/``date``/``UUID``, Pydantic's ``MISSING``
(omitted when unset), omits ``Hidden`` values, and refuses ``SecretStr`` / ``Encrypted`` values.

>>> import karu.jsonlib
>>> karu.jsonlib.dumps({"n": 1})
'{"n":1}'
"""

from __future__ import annotations

from karu._internal.json import (
    decode_json as loads,
)
from karu._internal.json import (
    encode_json as dumps_bytes,
)
from karu._internal.json import (
    encode_json_str as dumps,
)
from karu._internal.json import (
    html_safe_json_dumps,
)

__all__ = ["dumps", "dumps_bytes", "html_safe_json_dumps", "loads"]
