"""``client.fake_disk()``: a storage disk replaced for the length of a ``with`` block."""

from __future__ import annotations

from typing import Any, NoReturn

from karu.storage.manager import StorageManager
from karu.testing._fakes import Fake
from karu.testing.storage import StorageFake

__all__ = ["DiskFake"]


class DiskFake(Fake):
    """Replace one disk on enter and put it back on exit. ``as`` gives the ``StorageFake``."""

    def __init__(self, storage: StorageManager, name: str | None = None) -> None:
        self._storage = storage
        self._name = storage.default_name if name is None else name
        self._replaced: list[Any] = []

    def __enter__(self) -> StorageFake:  # ty: ignore[incompatible-method-override]
        previous = self._storage.disk(self._name) if self._storage.has(self._name) else None
        fake = self._storage.fake(self._name)
        self._replaced.append(previous)
        self.entered = True
        return fake

    async def __aenter__(self) -> StorageFake:  # ty: ignore[incompatible-method-override]
        return self.__enter__()

    def _uninstall(self) -> None:
        if self._replaced:
            self._storage.restore(self._name, self._replaced.pop())

    def __getattr__(self, name: str) -> NoReturn:
        if name.startswith("_"):
            raise AttributeError(name)
        raise RuntimeError(
            f"{name!r} belongs to the disk that `with client.fake_disk(...) as disk:` gives you; "
            "client.fake_disk() itself replaces nothing."
        )
