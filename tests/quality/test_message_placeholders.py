"""``karu.i18n.gettext`` fills ``{name}`` only, so no message may use ``%(name)s``."""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).parents[2]
_PRINTF = re.compile(r"%\(\w+\)[a-z]")


def test_no_message_of_a_package_uses_printf_placeholders() -> None:
    catalogs = [
        *(_REPO_ROOT / "packages").glob("*/src/**/*.po"),
        *(_REPO_ROOT / "starter" / "locales").glob("**/*.po"),
    ]
    assert catalogs
    found = [
        str(path.relative_to(_REPO_ROOT))
        for path in catalogs
        if _PRINTF.search(path.read_text("utf-8"))
    ]
    assert found == []
