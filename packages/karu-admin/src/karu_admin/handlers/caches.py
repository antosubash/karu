"""The app's cache stores, and clearing one."""

from __future__ import annotations

from karu import require_app
from karu.cache import MemoryStore
from karu.errors import NotFoundError
from karu.i18n import ngettext
from karu.web import Request, Response, redirect

from karu_admin.display import key_from, key_text
from karu_admin.history import remember
from karu_admin.pages import page
from karu_admin.urls import address


async def index(_request: Request) -> Response:
    """List the stores by name. What is in them stays out of the panel."""
    cache = require_app("karu_admin").cache
    rows = [
        {
            "name": name,
            "kind": type(cache.use(name).store).__name__,
            "in_memory": isinstance(cache.use(name).store, MemoryStore),
            "clear_url": address("caches.destroy", key_text(name)),
        }
        for name in cache.stores()
    ]
    return await page("caches/index", {"tool": "caches", "rows": rows})


async def destroy(request: Request) -> Response:
    """Delete everything in one store."""
    cache = require_app("karu_admin").cache
    name = key_from(request.path_value("store"))
    if name not in cache.stores():
        raise NotFoundError
    count = await cache.use(name).flush()
    await remember("cache.clear", name)
    text = ngettext(
        "Deleted {n} entry of {store}.", "Deleted {n} entries of {store}.", count, store=name
    )
    request.session.flash("admin_status", text)
    return redirect(address("caches.index"), status=303)
