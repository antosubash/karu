"""Plain-dict presenters (keeps relation fields and storage keys out of API payloads)."""

from __future__ import annotations

from typing import Any

from renderfarm.models import Frame, Render, Scene


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def scene_dict(scene: Scene) -> dict[str, Any]:
    return {
        "id": scene.id,
        "name": scene.name,
        "size": scene.size,
        "frames": scene.frames,
        "preview_url": f"/storage/{scene.preview_path}" if scene.preview_path else None,
        "created_at": _iso(scene.created_at),
    }


def render_dict(render: Render) -> dict[str, Any]:
    return {
        "id": render.id,
        "scene_id": render.scene_id,
        "status": render.status,
        "total_frames": render.total_frames,
        "connection": render.connection,
        "batch_id": render.batch_id,
        "checksum": render.checksum,
        "created_at": _iso(render.created_at),
        "finished_at": _iso(render.finished_at),
    }


def frame_dict(frame: Frame) -> dict[str, Any]:
    return {
        "number": frame.number,
        "status": frame.status,
        "runs": frame.runs,
        "worker_pid": frame.worker_pid,
        "checksum": frame.checksum,
        "error": frame.error,
    }
