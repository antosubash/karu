"""URLs and signature checks shared by the disks that Karu itself serves over HTTP."""

from __future__ import annotations

from datetime import timedelta

from karu._internal.protocols import Clock, EncrypterProtocol
from karu.storage.contracts import SignedRequest, VerifiedStorageSignature
from karu.storage.signing import build_storage_url, sign_storage_request, verify_storage_request

__all__ = ["ServedDisk", "name_disk"]


class ServedDisk:
    """Base of ``LocalDisk`` and ``MemoryDisk``: options for, and URLs to, the storage routes.

    ``name`` is part of every signature. Disks that share an encrypter and a ``url_prefix`` need
    different names, or a URL signed for one also works on the other. A disk without a name gets
    the one it is registered under.
    """

    def __init__(
        self,
        *,
        name: str = "",
        public: bool = False,
        url_prefix: str = "/storage",
        base_url: str = "",
        encrypter: EncrypterProtocol | None = None,
        clock: Clock | None = None,
        cache_control: str = "",
    ) -> None:
        self.public = public
        self.cache_control = cache_control
        self._name = name
        self._url_prefix = url_prefix
        self._base_url = base_url
        self._encrypter = encrypter
        self._clock = clock

    def use_default_name(self, name: str) -> None:
        """Use ``name`` in signatures unless the disk was given one."""
        self._name = self._name or name

    def url(self, path: str) -> str:
        return build_storage_url(self._base_url, self._url_prefix, path)

    def temporary_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
    ) -> SignedRequest:
        return self._sign("GET", path, expires_in, filename=filename)

    def temporary_upload_url(
        self,
        path: str,
        expires_in: timedelta,
        *,
        content_type: str | None = None,
    ) -> SignedRequest:
        return self._sign("PUT", path, expires_in, content_type=content_type)

    def _sign(
        self,
        method: str,
        path: str,
        expires_in: timedelta,
        *,
        filename: str | None = None,
        content_type: str | None = None,
    ) -> SignedRequest:
        return sign_storage_request(
            method=method,
            path=path,
            expires_in=expires_in,
            encrypter=self._encrypter,
            clock=self._clock,
            url_prefix=self._url_prefix,
            base_url=self._base_url,
            filename=filename,
            content_type=content_type,
            disk_name=self._name,
        )

    def verify_signed_request(
        self,
        method: str,
        path: str,
        raw_query: str | bytes,
        *,
        content_type: str | None = None,
        url_prefix: str | None = None,
    ) -> VerifiedStorageSignature:
        return verify_storage_request(
            method=method,
            path=path,
            raw_query=raw_query,
            encrypter=self._encrypter,
            clock=self._clock,
            url_prefix=self._url_prefix if url_prefix is None else url_prefix,
            content_type=content_type,
            disk_name=self._name,
        )


def name_disk(disk: object, name: str) -> None:
    """Give a disk without a name of its own the one it is registered under."""
    # Looked up by name, so that it also reaches a disk inside a wrapper with __getattr__.
    use_name = getattr(disk, "use_default_name", None)
    if callable(use_name):
        use_name(name)
