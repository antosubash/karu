"""Console command to publish package views and vendor assets into app directories."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

from karu._internal.fs import resolve_app_root
from karu._internal.scope import get_attr_without_masking
from karu.console._args import flag_value, has_flag
from karu.console.command import ConsoleContext
from karu.view.engine import validate_namespace

__all__ = ["VendorPublishCommand"]


def _copy_tree(src_root: Path, dst_root: Path, *, force: bool) -> tuple[int, int]:
    if not src_root.is_dir():
        return 0, 0
    resolved_src = src_root.resolve()
    copied = 0
    skipped = 0
    for item in sorted(src_root.rglob("*")):
        try:
            resolved = item.resolve()
        except (OSError, ValueError):
            continue
        if not resolved.is_relative_to(resolved_src) or not resolved.is_file():
            continue
        rel = item.relative_to(src_root)
        target = dst_root / rel
        if target.exists() and not force:
            skipped += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(resolved, target)
        copied += 1
    return copied, skipped


class VendorPublishCommand:
    """Copy registered package views and vendor assets into the application tree."""

    name = "vendor:publish"
    with_startup_hooks = False
    description = "Publish package views and vendor assets to the application."
    usage = "vendor:publish [--namespace=<ns>] [--force]"

    async def handle(self, c: ConsoleContext) -> int:
        if c.app is None:
            c.error("vendor:publish requires an application instance.")
            return 1

        raw_ns = flag_value(c.args, "--namespace") or c.options.get("namespace")
        filter_ns: str | None = None
        if raw_ns is not None:
            try:
                filter_ns = validate_namespace(str(raw_ns))
            except ValueError as exc:
                c.error(str(exc))
                return 1

        force = bool(c.force or c.options.get("force") or has_flag(c.args, "--force"))
        app_root = resolve_app_root(c.app)

        total_copied = 0
        total_skipped = 0

        views_engine = get_attr_without_masking(c.app, "views")
        if views_engine is not None and hasattr(views_engine, "namespaces"):
            view_ns: Mapping[str, Path] = views_engine.namespaces()
            for ns, src in sorted(view_ns.items()):
                if filter_ns is not None and ns != filter_ns:
                    continue
                dst = app_root / "resources" / "views" / "vendor" / ns
                copied, skipped = _copy_tree(Path(src), dst, force=force)
                total_copied += copied
                total_skipped += skipped
                c.info(f"views/{ns}: copied {copied}, skipped {skipped}")

        vendor_assets = get_attr_without_masking(c.app, "vendor_assets")
        if vendor_assets is not None and hasattr(vendor_assets, "namespaces"):
            asset_ns: Mapping[str, Path] = vendor_assets.namespaces()
            for ns, src in sorted(asset_ns.items()):
                if filter_ns is not None and ns != filter_ns:
                    continue
                dst = app_root / "public" / "vendor" / ns
                copied, skipped = _copy_tree(Path(src), dst, force=force)
                total_copied += copied
                total_skipped += skipped
                c.info(f"assets/{ns}: copied {copied}, skipped {skipped}")

        c.info(f"Published {total_copied} file(s), skipped {total_skipped}.")
        return 0
