"""In-memory StorageFake: a MemoryDisk with rich assertions."""

from __future__ import annotations

from karu.storage.memory import MemoryDisk
from karu.storage.path_safety import filter_listed_keys, normalize_prefix, normalize_storage_path

__all__ = ["StorageFake"]


class StorageFake(MemoryDisk):
    """Test double: a ``MemoryDisk`` with synchronous state assertions."""

    def assert_exists(self, path: str) -> None:
        norm = normalize_storage_path(path)
        if norm not in self._files:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")

    def assert_missing(self, path: str) -> None:
        norm = normalize_storage_path(path)
        if norm in self._files:
            raise AssertionError(f"Expected file {norm!r} to be missing on fake disk.")

    def assert_content(self, path: str, expected: bytes | str) -> None:
        norm = normalize_storage_path(path)
        entry = self._files.get(norm)
        if entry is None:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")
        expected_bytes = expected.encode("utf-8") if isinstance(expected, str) else expected
        if entry[0] != expected_bytes:
            raise AssertionError(
                f"Content mismatch for {norm!r}: expected {expected_bytes!r}, got {entry[0]!r}."
            )

    def assert_size(self, path: str, expected: int) -> None:
        norm = normalize_storage_path(path)
        entry = self._files.get(norm)
        if entry is None:
            raise AssertionError(f"Expected file {norm!r} to exist on fake disk.")
        actual = len(entry[0])
        if actual != expected:
            raise AssertionError(f"Size mismatch for {norm!r}: expected {expected}, got {actual}.")

    def assert_count(self, expected: int, prefix: str = "") -> None:
        actual = len(filter_listed_keys(self._files, prefix))
        if actual != expected:
            norm_prefix = normalize_prefix(prefix)
            raise AssertionError(
                f"Count mismatch for prefix {norm_prefix!r}: expected {expected}, got {actual}."
            )
