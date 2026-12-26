"""The images of a bundle: finding where content uses them, and giving them new addresses.

Content names an image by its address, which holds the id of a row. Another database numbers its
rows differently, so a bundle carries each image with the addresses it had, and an import
replaces those with the addresses the image has there.
"""

from __future__ import annotations

import base64
import contextlib
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from karu import db, services_of
from karu.storage import FileNotFoundOnDiskError

from karu_pages.media import media_disk, media_url, save_media_bytes
from karu_pages.models import MediaAsset
from karu_pages.settings import Settings
from karu_pages.urls import address

# A path on this site, not the end of a longer one or of another site's address.
_BEFORE = r"(?<![\w./:-])"
_MEDIA_PATH = r"(?:/[\w.~-]+)+/(?:_media/(\d+)|media/(\d+)/file)"


@dataclass(frozen=True, slots=True)
class BundleMedia:
    """One image of a bundle."""

    urls: tuple[str, ...]
    filename: str
    alt: str
    data: bytes


def is_media_url(url: object) -> bool:
    """Return whether ``url`` has the form of an address of an uploaded image."""
    return isinstance(url, str) and re.fullmatch(_MEDIA_PATH, url) is not None


def map_strings(value: Any, change: Callable[[str], str]) -> Any:  # noqa: ANN401 - JSON
    """Return a copy of the JSON value ``value`` with ``change`` applied to each string."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, Mapping):
        return {key: map_strings(item, change) for key, item in value.items()}
    if isinstance(value, list):
        return [map_strings(item, change) for item in value]
    return value


def rewriter(addresses: Mapping[str, str]) -> Callable[[Any], Any]:
    """Return a function replacing each old address in a JSON value by its new one."""
    if not addresses:
        return lambda value: value
    # One pass, so that a new address that equals another old one is not replaced again.
    pattern = _pattern_of(addresses)

    def change(text: str) -> str:
        return pattern.sub(lambda m: addresses[m.group()], text)

    return lambda value: map_strings(value, change)


def _pattern_of(addresses: Collection[str]) -> re.Pattern[str]:
    """Return a pattern matching each of ``addresses`` where content names it."""
    longest_first = sorted(addresses, key=len, reverse=True)
    return re.compile(_BEFORE + "(?:" + "|".join(map(re.escape, longest_first)) + r")(?![\w/])")


def named_in(content: Any, addresses: Collection[str]) -> set[str]:  # noqa: ANN401 - JSON
    """Return those of ``addresses`` that ``content`` names."""
    found: set[str] = set()
    if not addresses:
        return found
    pattern = _pattern_of(addresses)

    def note(text: str) -> str:
        found.update(pattern.findall(text))
        return text

    map_strings(content, note)
    return found


def _references(content: Any) -> dict[int, set[str]]:  # noqa: ANN401 - JSON
    """Return the ids of the images that ``content`` names, with the addresses used."""
    found: dict[int, set[str]] = {}
    # This app's own routes only: the id in another path is not one of these rows. Content can
    # hold the builder's address from before the app had public pages.
    routes = ["media.show"]
    if services_of(Settings).public_path is not None:
        routes.append("public.media.show")
    shapes = []
    for route in routes:
        head, tail = address(route, 0).rsplit("/0", 1)
        shapes.append(re.escape(head) + r"/(\d+)" + re.escape(tail))
    pattern = re.compile(_BEFORE + "(?:" + "|".join(shapes) + r")(?![\w/])")

    def note(text: str) -> str:
        for match in pattern.finditer(text):
            number = next(group for group in match.groups() if group is not None)
            found.setdefault(int(number), set()).add(match.group())
        return text

    map_strings(content, note)
    return found


async def export_media(
    content: Any,  # noqa: ANN401
    *,
    read: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return the images ``content`` uses, and the addresses whose image is gone.

    With ``read=False`` no file is read: an entry has an empty ``data``, and the ``size`` in
    bytes that the file should have.
    """
    references = _references(content)
    if not references:
        return [], []
    async with db.session(read_only=True) as session:
        stmt = sa.select(MediaAsset).where(MediaAsset.id.in_(references)).order_by(MediaAsset.id)
        assets = {asset.id: asset for asset in (await session.scalars(stmt)).all()}
    exported: list[dict[str, Any]] = []
    missing: list[str] = []
    for asset_id in sorted(references):
        urls = sorted(references[asset_id])
        asset = assets.get(asset_id)
        data = None
        if asset is not None and not read:
            data = b"" if await media_disk().exists(asset.storage_path) else None
        elif asset is not None:
            with contextlib.suppress(FileNotFoundOnDiskError):
                data = await media_disk().get(asset.storage_path)
        if asset is None or data is None:
            missing.extend(urls)
            continue
        exported.append(
            {
                "urls": urls,
                "filename": asset.filename,
                "alt": asset.alt,
                "data": base64.b64encode(data).decode("ascii"),
                **({} if read else {"size": asset.size_bytes}),
            }
        )
    return exported, missing


async def _find_same(item: BundleMedia) -> int | None:
    """Return the id of an image already here with the bytes of ``item``."""
    stmt = sa.select(MediaAsset).where(MediaAsset.size_bytes == len(item.data))
    async with db.session(read_only=True) as session:
        candidates = (await session.scalars(stmt.order_by(MediaAsset.id))).all()
    for asset in candidates:
        try:
            if await media_disk().get(asset.storage_path) == item.data:
                return asset.id
        except FileNotFoundOnDiskError:
            continue
    return None


async def find_existing(items: Sequence[BundleMedia]) -> tuple[dict[str, str], list[BundleMedia]]:
    """Split ``items`` into new addresses for those already here, and those still to add."""
    addresses: dict[str, str] = {}
    new: list[BundleMedia] = []
    for item in items:
        asset_id = await _find_same(item)
        if asset_id is None:
            new.append(item)
        else:
            addresses.update(dict.fromkeys(item.urls, media_url(asset_id)))
    return addresses, new


async def add_media(items: Iterable[BundleMedia], *, author_id: str | None) -> dict[str, str]:
    """Store ``items`` and return their new addresses.

    Those stored before a failure stay: a concurrent import may be using them already.
    """
    addresses: dict[str, str] = {}
    for item in items:
        asset = await save_media_bytes(
            filename=item.filename, data=item.data, alt=item.alt, author_id=author_id
        )
        addresses.update(dict.fromkeys(item.urls, media_url(asset.id)))
    return addresses
