"""Per-App named storage disk registry (zero global mutable state)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from karu.storage.contracts import Disk, StorageError

if TYPE_CHECKING:
    from karu.testing.storage import StorageFake

__all__ = ["StorageManager"]


class StorageManager:
    """Per-application registry of named ``Disk`` instances."""

    def __init__(
        self,
        *,
        default: str = "local",
        disks: Mapping[str, Disk] | None = None,
    ) -> None:
        self._default_name = default
        self._disks: dict[str, Disk] = dict(disks) if disks else {}

    @property
    def default_name(self) -> str:
        return self._default_name

    def register(self, name: str, disk: Disk, *, default: bool = False) -> None:
        """Register or replace a named disk on this manager."""
        if not name or not name.strip():
            raise StorageError("Disk name must be a non-empty string.")
        self._disks[name] = disk
        if default:
            self._default_name = name

    def has(self, name: str) -> bool:
        return name in self._disks

    def names(self) -> tuple[str, ...]:
        return tuple(self._disks)

    def disk(self, name: str | None = None) -> Disk:
        """Resolve a named disk or the default disk."""
        target = self._default_name if name is None else name
        found = self._disks.get(target)
        if found is None:
            raise StorageError(f"Storage disk {target!r} is not configured.")
        return found

    def fake(self, name: str | None = None) -> StorageFake:
        """Swap the named (or default) disk for an isolated ``StorageFake``."""
        from karu.storage.memory import MemoryDisk
        from karu.testing.storage import StorageFake

        target = self._default_name if name is None else name
        raw_existing = self._disks.get(target)
        existing = raw_existing.disk if isinstance(raw_existing, StorageFake) else raw_existing
        raw_default = self._disks.get(self._default_name)
        default_disk = raw_default.disk if isinstance(raw_default, StorageFake) else raw_default
        fallback = existing if existing is not None else default_disk
        memory = MemoryDisk(
            public=bool(getattr(existing, "public", False)) if existing is not None else False,
            url_prefix=getattr(existing, "_url_prefix", "/storage")
            if existing is not None
            else "/storage",
            base_url=getattr(existing, "_base_url", "") if existing is not None else "",
            encrypter=getattr(fallback, "_encrypter", None) if fallback is not None else None,
            clock=getattr(fallback, "_clock", None) if fallback is not None else None,
        )
        fake_disk = StorageFake(memory)
        self._disks[target] = fake_disk
        return fake_disk
