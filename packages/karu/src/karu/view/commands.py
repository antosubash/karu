"""Console command to publish package views and vendor assets into app directories."""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path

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
        views = get_attr_without_masking(c.app, "views")
        assets = get_attr_without_masking(c.app, "vendor_assets")
        # Published files go where the app looks for them first, wherever it keeps its folders.
        targets: list[tuple[str, Mapping[str, Path], Path]] = []
        if views is not None:
            targets.append(("views", views.namespaces(), views.views_dir / "vendor"))
        if assets is not None and assets.published_dir is not None:
            targets.append(("assets", assets.namespaces(), assets.published_dir))

        total_copied = total_skipped = 0
        for kind, namespaces, destination in targets:
            for ns, source in sorted(namespaces.items()):
                if filter_ns is not None and ns != filter_ns:
                    continue
                copied, skipped = _copy_tree(source, destination / ns, force=force)
                total_copied += copied
                total_skipped += skipped
                c.info(f"{kind}/{ns}: copied {copied}, skipped {skipped}")

        c.info(f"Published {total_copied} file(s), skipped {total_skipped}.")
        return 0
