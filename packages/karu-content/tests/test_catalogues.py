"""The package's translations stay complete."""

from __future__ import annotations

from pathlib import Path

from babel.messages.pofile import read_po

import karu_content

_LOCALES = Path(karu_content.__file__).parent / "locales"


def _message_ids(language: str) -> set[str]:
    catalogue = _LOCALES / language / "LC_MESSAGES" / "messages.po"
    with catalogue.open("rb") as file:
        return {str(message.id) for message in read_po(file) if message.id}


def test_arabic_translates_the_same_messages_as_spanish() -> None:
    assert _message_ids("ar") == _message_ids("es")
