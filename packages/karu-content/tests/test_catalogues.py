"""The package's translations stay complete."""

from __future__ import annotations

import re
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


def test_every_arabic_text_is_filled_in_with_the_same_placeholders() -> None:
    with (_LOCALES / "ar" / "LC_MESSAGES" / "messages.po").open("rb") as file:
        for message in read_po(file):
            if message.id:
                assert message.string, message.id
                fields = [re.findall(r"\{\w+\}", str(t)) for t in (message.id, message.string)]
                assert sorted(fields[0]) == sorted(fields[1]), message.id
