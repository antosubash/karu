"""Per-App named storage disk registry (zero global mutable state)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from karu.storage._served_disk import name_disk
from karu.storage.contracts import Disk, StorageError

if TYPE_CHECKING:
    from karu.testing.storage import StorageFake

type StorageDriverFactory = Callable[[Mapping[str, Any]], Disk]

__all__ = ["CustomDisk", "StorageDriverFactory", "StorageManager"]


@dataclass(frozen=True, slots=True)
class CustomDisk:
    """Declarative disk configuration backed by a registered custom storage driver."""

    driver: str
    settings: Mapping[str, Any] = field(default_factory=dict)
    public: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "driver", self.driver.strip())


class StorageManager:
    """Per-application registry of named ``Disk`` instances and custom storage drivers."""

    def __init__(
        self,
        *,
        default: str = "local",
        disks: Mapping[str, Disk | CustomDisk] | None = None,
        drivers: Mapping[str, StorageDriverFactory] | None = None,
    ) -> None:
        self._default_name = default
        self._drivers: dict[str, StorageDriverFactory] = {}
        if drivers:
            for drv_name, factory in drivers.items():
                self.register_driver(drv_name, factory)
        self._disks: dict[str, Disk] = {}
        self._custom_disks: dict[str, CustomDisk] = {}
        if disks:
            for name, entry in disks.items():
                if isinstance(entry, CustomDisk):
                    self._custom_disks[name] = entry
                else:
                    name_disk(entry, name)
                    self._disks[name] = entry

    @property
    def default_name(self) -> str:
        return self._default_name

    def register_driver(self, name: str, factory: StorageDriverFactory) -> None:
        """Register or replace a custom storage driver factory by name."""
        cleaned = name.strip()
        if not cleaned:
            raise StorageError("Storage driver name must be a non-empty string.")
        if not callable(factory):
            raise TypeError(f"Storage driver {cleaned!r} must be callable.")
        self._drivers[cleaned] = factory

    def has_driver(self, name: str) -> bool:
        return name.strip() in self._drivers

    def driver_names(self) -> tuple[str, ...]:
        return tuple(self._drivers)

    def build(self, driver: str, /, **settings: Any) -> Disk:
        """Build an on-demand ``Disk`` from a registered custom storage driver."""
        cleaned = driver.strip()
        factory = self._drivers.get(cleaned)
        if factory is None:
            raise StorageError(f"Storage driver {cleaned!r} is not registered.")
        return factory(settings)

    def register(self, name: str, disk: Disk | CustomDisk, *, default: bool = False) -> None:
        """Register or replace a named disk on this manager."""
        if not name or not name.strip():
            raise StorageError("Disk name must be a non-empty string.")
        if isinstance(disk, CustomDisk):
            self._disks.pop(name, None)
            self._custom_disks[name] = disk
        else:
            self._custom_disks.pop(name, None)
            name_disk(disk, name)
            self._disks[name] = disk
        if default:
            self._default_name = name

    def has(self, name: str) -> bool:
        return name in self._disks or name in self._custom_disks

    def peek(self, name: str) -> Disk | None:
        """Return an already-instantiated disk without invoking a ``CustomDisk`` factory."""
        return self._disks.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self._disks, *self._custom_disks)))

    def disk(self, name: str | None = None) -> Disk:
        """Resolve a named disk or the default disk (instantiating CustomDisk lazily)."""
        target = self._default_name if name is None else name
        found = self._disks.get(target)
        if found is not None:
            return found
        spec = self._custom_disks.get(target)
        if spec is not None:
            built = self.build(spec.driver, **dict(spec.settings))
            name_disk(built, target)
            self._disks[target] = built
            return built
        raise StorageError(f"Storage disk {target!r} is not configured.")

    def restore(self, name: str, disk: Disk | None) -> None:
        """Put back the disk that ``fake()`` replaced, or remove ``name`` if there was none."""
        if disk is None:
            self._disks.pop(name, None)
        else:
            self._disks[name] = disk

    def fake(self, name: str | None = None) -> StorageFake:
        """Swap the named (or default) disk for an isolated ``StorageFake``.

        Faking a ``CustomDisk`` never invokes its driver factory.
        """
        from karu.testing.storage import StorageFake

        target = self._default_name if name is None else name
        existing = self._disks.get(target)
        custom_spec = self._custom_disks.get(target)
        signer = existing
        if not hasattr(existing, "_encrypter"):
            # Not registered, or a disk such as S3 that signs URLs without an encrypter.
            candidates = (self._disks.get(self._default_name), *self._disks.values())
            signer = next((d for d in candidates if getattr(d, "_encrypter", None)), None)
        fallback_public = bool(custom_spec.public) if custom_spec is not None else False
        is_public = bool(getattr(existing, "public", fallback_public))
        fake_disk = StorageFake(
            name=getattr(existing, "_name", target),
            public=is_public,
            url_prefix=getattr(existing, "_url_prefix", "/storage"),
            base_url=getattr(existing, "_base_url", ""),
            encrypter=getattr(signer, "_encrypter", None),
            clock=getattr(existing, "_clock", None) or getattr(signer, "_clock", None),
            cache_control=str(getattr(existing, "cache_control", "")),
        )
        self._disks[target] = fake_disk
        return fake_disk
