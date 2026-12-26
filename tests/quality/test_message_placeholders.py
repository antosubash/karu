"""``karu.i18n.gettext`` fills ``{name}`` only, so no message may use ``%(name)s``."""

from __future__ import annotations

import re
from pathlib import Path

_PACKAGES = Path(__file__).parents[2] / "packages"
_PRINTF = re.compile(r"%\(\w+\)[a-z]")


def test_no_message_of_a_package_uses_printf_placeholders() -> None:
    catalogs = list(_PACKAGES.glob("*/src/**/*.po"))
    assert catalogs
    found = [
        str(path.relative_to(_PACKAGES))
        for path in catalogs
        if _PRINTF.search(path.read_text("utf-8"))
    ]
    assert found == []
