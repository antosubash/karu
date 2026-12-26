"""Importing portable JSON bundles with dry-run preview and automatic pre-import snapshots."""

from __future__ import annotations

from typing import Any

from karu.auth import user
from karu.i18n import gettext as _
from karu.view import view
from karu.web import Request, Response, json_response, redirect

from karu_pages.export_check import export_problems
from karu_pages.sync import (
    IMPORT_MODES,
    MAX_IMPORT_BYTES,
    STATUS_POLICIES,
    BundleError,
    import_bundle,
)
from karu_pages.urls import address, admin_path


async def create(request: Request) -> Response:
    """Show the Dev-to-Prod Sync & Import page, and with ``?check=1`` what an export lacks."""
    check = request.query_params.get("check") == "1"
    return view(
        "pages::import",
        {
            "mode": "upsert",
            "status_policy": "preserve",
            "note": "",
            "bundle_text": "",
            "report": None,
            "errors": (),
            "admin_path": admin_path(request),
            "export_problems": await export_problems() if check else None,
        },
    )


async def store(request: Request) -> Response:
    """Preview (dry-run) or execute an atomic import with automatic pre-import snapshots."""
    if request.expects_json() and "multipart/form-data" not in (request.content_type or ""):
        return await _handle_json_import(request)

    form = await request.form()
    mode = str(form.get("mode", "upsert")).strip()
    if mode not in IMPORT_MODES:
        mode = "upsert"
    status_policy = str(form.get("status_policy", "preserve")).strip()
    if status_policy not in STATUS_POLICIES:
        status_policy = "preserve"
    note = str(form.get("note", "")).strip()[:255]
    dry_run = str(form.get("intent", "preview")).strip() == "preview"

    raw_text, read_error = await _read_bundle_from_form(request, form)
    if read_error is not None:
        return view(
            "pages::import",
            {
                "mode": mode,
                "status_policy": status_policy,
                "note": note,
                "bundle_text": raw_text,
                "report": None,
                "errors": (read_error,),
                "admin_path": admin_path(request),
            },
            status=422,
        )

    current = user()
    actor_id = str(current.auth_id()) if current is not None else None
    try:
        report = await import_bundle(
            raw_text,
            mode=mode,
            status_policy=status_policy,
            dry_run=dry_run,
            note=note,
            actor_id=actor_id,
        )
    except BundleError as exc:
        return view(
            "pages::import",
            {
                "mode": mode,
                "status_policy": status_policy,
                "note": note,
                "bundle_text": raw_text,
                "report": None,
                "errors": exc.errors,
                "admin_path": admin_path(request),
            },
            status=422,
        )

    if dry_run:
        return view(
            "pages::import",
            {
                "mode": mode,
                "status_policy": status_policy,
                "note": note,
                "bundle_text": raw_text,
                "report": report,
                "errors": (),
                "admin_path": admin_path(request),
            },
        )

    summary = _(
        "Import complete: %(created)d created, %(updated)d updated, "
        "%(unchanged)d unchanged, %(skipped)d skipped.",
        created=len(report.created),
        updated=len(report.updated),
        unchanged=len(report.unchanged),
        skipped=len(report.skipped),
    )
    summary += " " + _(
        "Synced sections: %(written)d written. Images: %(added)d added.",
        written=len(report.synced_created) + len(report.synced_updated),
        added=report.media_added,
    )
    if report.homepages:
        summary += " " + _("New homepage: %(slugs)s.", slugs=", ".join(report.homepages))
    if left := [slug for slug in report.synced_skipped if slug not in report.synced_held]:
        summary += " " + _("Synced sections left as they were: %(slugs)s.", slugs=", ".join(left))
    if report.synced_held:
        summary += " " + _(
            "Headers and footers not created, because an import as drafts adds none that "
            "would show on live pages at once: %(slugs)s.",
            slugs=", ".join(report.synced_held),
        )
    if report.batch_id:
        summary += " " + _(
            "%(count)d automatic backup snapshot(s) saved under batch %(batch)s.",
            count=report.snapshots_created,
            batch=report.batch_id,
        )
        request.session.flash("pages_status", summary)
        return redirect(f"{address('snapshots.index')}?batch={report.batch_id}", status=303)

    request.session.flash("pages_status", summary)
    return redirect(address("index"), status=303)


async def _handle_json_import(request: Request) -> Response:
    try:
        payload = await request.json()
    except Exception:
        return json_response({"error": _("Request body must be valid JSON.")}, status=422)
    if not isinstance(payload, dict):
        return json_response({"error": _("Request body must be a JSON object.")}, status=422)

    bundle: Any = payload.get("bundle", payload)
    raw_mode = payload.get("mode")
    if raw_mode is None:
        mode = "upsert"
    elif isinstance(raw_mode, str):
        mode = raw_mode.strip()
    else:
        return json_response({"error": _("Import mode must be a string.")}, status=422)

    raw_policy = payload.get("status_policy")
    if raw_policy is None:
        status_policy = "preserve"
    elif isinstance(raw_policy, str):
        status_policy = raw_policy.strip()
    else:
        return json_response({"error": _("Status policy must be a string.")}, status=422)

    raw_note = payload.get("note")
    if raw_note is None:
        note = ""
    elif isinstance(raw_note, str):
        note = raw_note.strip()[:255]
    else:
        return json_response({"error": _("Backup note must be a string.")}, status=422)

    dry_run = bool(payload.get("dry_run", False))
    current = user()
    actor_id = str(current.auth_id()) if current is not None else None

    try:
        report = await import_bundle(
            bundle,
            mode=mode,
            status_policy=status_policy,
            dry_run=dry_run,
            note=note,
            actor_id=actor_id,
        )
    except BundleError as exc:
        return json_response({"error": str(exc), "errors": list(exc.errors)}, status=422)

    return json_response(report.to_dict())


async def _read_bundle_from_form(request: Request, form: Any) -> tuple[str, str | None]:  # noqa: ANN401
    upload = await request.file("bundle_file")
    if upload is not None:
        raw_bytes = await upload.read(MAX_IMPORT_BYTES + 1)
        if len(raw_bytes) > MAX_IMPORT_BYTES:
            return "", _(
                "Uploaded bundle exceeds the %(limit)d MB limit.",
                limit=MAX_IMPORT_BYTES // (1024 * 1024),
            )
        try:
            return raw_bytes.decode("utf-8"), None
        except UnicodeDecodeError:
            return "", _("Uploaded file must be UTF-8 encoded JSON.")

    pasted = str(form.get("bundle_json", "")).strip()
    if not pasted:
        return "", _("Upload a JSON export file or paste a JSON bundle to continue.")
    return pasted, None
