"""Files that are chosen in a form, for a column that holds their path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import KW_ONLY, dataclass
from types import TracebackType
from typing import Any, Self

from karu import require_app
from karu.storage import store_upload
from karu.validation import FileRule, UploadFile

__all__ = ["StoredFiles", "Upload", "accept_for"]


@dataclass(frozen=True, slots=True)
class Upload:
    """A column that the form fills with the path of a file: ``uploads={Post.image: Upload()}``."""

    directory: str = ""
    """The folder on the disk. The file gets a random name in it."""

    _: KW_ONLY

    disk: str | None = None
    """The name of the disk. By default the app's default disk."""

    rule: FileRule | None = None
    """What a file has to be, such as ``ImageRule(max_bytes=2_000_000)``."""


def accept_for(rule: FileRule | None) -> str:
    """Return an HTML ``accept`` attribute derived from ``rule``, or ``""``."""
    return rule.accept if rule is not None else ""


class StoredFiles:
    """The files that one request stores. They are deleted again if the record isn't saved.

    Call ``keep()`` once nothing but the commit is left. If the commit itself fails, the files
    stay, because a lost connection doesn't tell whether the record was saved.
    """

    def __init__(self) -> None:
        self._stored: list[tuple[str | None, str]] = []
        self._kept = False

    async def store(
        self, uploads: Mapping[str, Upload], values: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Return the values with each chosen file stored, and its path in its place."""
        stored = dict(values)
        for name, value in values.items():
            if isinstance(value, UploadFile):
                upload = uploads[name]
                path = await store_upload(value, upload.directory, disk=upload.disk)
                self._stored.append((upload.disk, path))
                stored[name] = path
        return stored

    def keep(self) -> None:
        """Leave the files where they are, because the record refers to them now."""
        self._kept = True

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if kind is None or self._kept:
            return
        app = require_app("karu_admin")
        for disk, path in self._stored:
            try:
                await app.storage.disk(disk).delete(path)
            except Exception as exc:  # the others still have to go, and the first error matters
                await app.error_reporter.report(exc, phase="admin.uploads")
