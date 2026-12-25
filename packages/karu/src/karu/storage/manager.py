"""Per-App named storage disk registry (zero global mutable state)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from karu.storage._served_disk import name_disk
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
        for name, disk in self._disks.items():
            name_disk(disk, name)

    @property
    def default_name(self) -> str:
        return self._default_name

    def register(self, name: str, disk: Disk, *, default: bool = False) -> None:
        """Register or replace a named disk on this manager."""
        if not name or not name.strip():
            raise StorageError("Disk name must be a non-empty string.")
        name_disk(disk, name)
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

    def restore(self, name: str, disk: Disk | None) -> None:
        """Put back the disk that ``fake()`` replaced, or remove ``name`` if there was none."""
        if disk is None:
            self._disks.pop(name, None)
        else:
            self._disks[name] = disk

    def fake(self, name: str | None = None) -> StorageFake:
        """Swap the named (or default) disk for an isolated ``StorageFake``."""
        from karu.testing.storage import StorageFake

        target = self._default_name if name is None else name
        existing = self._disks.get(target)
        signer = existing
        if not hasattr(existing, "_encrypter"):
            # Not registered, or a disk such as S3 that signs URLs without an encrypter.
            candidates = (self._disks.get(self._default_name), *self._disks.values())
            signer = next((d for d in candidates if getattr(d, "_encrypter", None)), None)
        fake_disk = StorageFake(
            name=getattr(existing, "_name", target),
            public=bool(getattr(existing, "public", False)),
            url_prefix=getattr(existing, "_url_prefix", "/storage"),
            base_url=getattr(existing, "_base_url", ""),
            encrypter=getattr(signer, "_encrypter", None),
            clock=getattr(existing, "_clock", None) or getattr(signer, "_clock", None),
            cache_control=str(getattr(existing, "cache_control", "")),
        )
        self._disks[target] = fake_disk
        return fake_disk
