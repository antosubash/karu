"""The visual editor that pages and synced sections share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

from karu import require_app, services_of
from karu.auth import user
from karu.dates import app_timezone
from karu.i18n import gettext as _
from karu.i18n import use_locale
from karu.view import view
from karu.web import Response

from karu_pages.mounts import safe_json
from karu_pages.renderer import render_blocks
from karu_pages.scheduling import OVERDUE_AFTER
from karu_pages.settings import Settings
from karu_pages.urls import address


async def editor_view(
    *,
    kind: str,
    record: Mapping[str, Any],
    blocks: Sequence[Mapping[str, Any]],
    urls: Mapping[str, str],
    context: Mapping[str, Any],
) -> Response:
    """Render the Studio editor for ``page``, ``synced``, ``header``, or ``footer``."""
    settings = services_of(Settings)
    canvas_html = await render_blocks(
        blocks, editing=True, registry=settings.registry, locale=record.get("locale")
    )
    current = user()
    actor_id = current.auth_id() if current is not None else ""
    bootstrap = {
        "kind": kind,
        "overdue_after_ms": OVERDUE_AFTER // timedelta(milliseconds=1),
        # Unsaved work is kept in the browser under this name, apart for each person and record.
        "draft_key": f"karu-pages:draft:{settings.editor_path}:{actor_id}:{kind}:{record['id']}",
        "page": {**record, "blocks": list(blocks)},
        "components": settings.registry.schema_payload(),
        "defaults": new_block_defaults(record.get("locale") or settings.default_locale),
        "time_zone": str(app_timezone()),
        "icons": settings.icons,
        "urls": {
            "index": address("index"),
            "login": address("login"),
            "session": address("session.show"),
            "render": address("previews.store"),
            "render_block": address("block_previews.store"),
            "media": address("media.index"),
            "media_upload": address("media.store"),
            "menus": address("menus.index"),
            "synced_blocks": address("synced_blocks.index"),
            **urls,
        },
        "labels": _labels(),
    }
    return view(
        "pages::editor",
        {
            **context,
            "kind": kind,
            "canvas_html": canvas_html,
            "bootstrap_json": safe_json(bootstrap),
            "extra_stylesheets": settings.stylesheets,
            "extra_scripts": settings.scripts,
        },
    )


def new_block_defaults(locale: str) -> dict[str, dict[str, Any]]:
    """Return the texts of new blocks on a page in ``locale``.

    In a language the app doesn't have, they are as the components wrote them.
    """
    registry = services_of(Settings).registry
    matched = require_app("karu_pages").translations.match(locale)
    if matched is None:
        return registry.defaults_payload(str)
    with use_locale(matched):
        return registry.defaults_payload(_)


def _labels() -> dict[str, str]:
    return {
        "saved": _("Saved"),
        "saving": _("Saving…"),
        "publishes": _("Publishes"),
        "unpublishes": _("Unpublishes"),
        "overdue": _("Overdue: scheduled tasks are not running"),
        "time_zone": _("Times are in"),
        "unsaved": _("Unsaved changes"),
        "save_failed": _("Could not save changes"),
        "published": _("Published"),
        "draft": _("Draft"),
        "publish": _("Publish"),
        "publish_changes": _("Publish changes"),
        "unpublished_changes": _("Unpublished changes"),
        "unpublish": _("Unpublish"),
        "empty_canvas": _("Drag a component from the left or click one to start building."),
        "select_block": _("Select a block on the canvas to edit its properties."),
        "add_item": _("Add item"),
        "choose_one": _("Choose…"),
        "nothing_to_choose": _("None yet"),
        "not_found": _("not found"),
        "remove": _("Remove"),
        "move_up": _("Move up"),
        "move_down": _("Move down"),
        "duplicate": _("Duplicate"),
        "delete": _("Delete"),
        "drop_here": _("Drop blocks here"),
        "confirm_delete_page": _("Delete this page permanently?"),
        "view_live": _("View live"),
        "item": _("Item"),
        "no_matches": _("No matching components"),
        "layers_empty": _("No blocks yet"),
        "history_empty": _("No snapshots yet. Every save, publish, and import creates one."),
        "restore": _("Restore"),
        "preview": _("Preview"),
        "restoring": _("Restoring…"),
        "restored": _("Restored from snapshot"),
        "restored_unpublished": _("Restored as unpublished changes"),
        "restored_draft": _("Restored as a draft"),
        "snapshot_saved": _("Snapshot saved"),
        "confirm_restore": _(
            "Restore this snapshot? Your current page state will be snapshotted first."
        ),
        "blocks_label": _("blocks"),
        "upload_image": _("Upload"),
        "choose_media": _("Library"),
        "uploading": _("Uploading…"),
        "share_copied": _("Preview link copied to clipboard"),
        "leave_warning": _("You have unsaved changes. Leave without saving?"),
        "block_copied": _("Block copied"),
        "session_ended": _(
            "You are signed out. Your changes are still here: sign in, then try again."
        ),
        "offline": _("Could not reach the server. Your changes are still here."),
        "draft_found": _("You have changes from {time} that were never saved."),
        "draft_stale": _(
            "This was saved again after those changes were made. Restoring them and saving "
            "replaces the newer version."
        ),
    }
