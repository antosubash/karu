"""Route registration (web = HTML + storage mounts, api = stateless JSON)."""

from __future__ import annotations

from karu.config import Config
from karu.middleware import ValidateSignature
from karu.rate import Throttle
from karu.routing import Router
from karu.storage import mount_storage_routes
from karu.web import Limits
from renderfarm.handlers import files, pages, queue_admin, renders, scenes, stream


def web(router: Router, cfg: Config) -> None:
    del cfg
    router.get("/", pages.dashboard).name("dashboard")
    mount_storage_routes(router, "public", prefix="/storage")  # public disk, no signature
    mount_storage_routes(router, "local", prefix="/files")  # private disk, signed URLs only


def api(router: Router, cfg: Config) -> None:
    del cfg
    router.get("/ping", pages.ping).name("api.ping")

    router.post("/scenes", scenes.store).name("scenes.store").middleware(
        Throttle(max_attempts=120, decay_seconds=60.0)
    ).limits(Limits(body=256 * 1024, uploads=1024 * 1024, max_files=2))
    router.get("/scenes", scenes.index).name("scenes.index")
    router.get("/scenes/{scene}", scenes.show).name("scenes.show")
    router.delete("/scenes/{scene}", scenes.destroy).name("scenes.destroy")

    router.post("/renders", renders.store).name("renders.store")
    router.get("/renders", renders.index).name("renders.index")
    router.get("/renders/{render}", renders.show).name("renders.show")
    router.get("/renders/{render}/frames", renders.frames).name("renders.frames")
    router.get("/renders/{render}/events", stream.render_events).name("renders.events")
    router.get("/renders/{render}/links", files.links).name("renders.links")
    router.get("/renders/{render}/download", files.download).name("renders.download").middleware(
        ValidateSignature()
    )

    router.get("/queue", queue_admin.stats).name("queue.stats")
    router.get("/queue/failed", queue_admin.failed).name("queue.failed")
    router.post("/queue/failed/{uuid}/retry", queue_admin.retry).name("queue.retry")
