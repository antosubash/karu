"""Public pages: welcome (Jinja + head + JSON-LD), node info and health helpers."""

from __future__ import annotations

import os

from karu import require_app
from karu.auth import user as auth_user
from karu.head import Head, jsonld
from karu.view import view
from karu.web import Request, Response, redirect
from karu.web import json as json_response


async def welcome(r: Request) -> Response:
    if auth_user() is not None:
        return redirect("/boards")
    app = require_app("kanban")
    head = (
        Head(app.head_config)
        .title("Collaborative boards")
        .description("Real-time kanban boards with presence, built on Karu.")
        .canonical(r.root + "/")
        .og("type", "website")
        .json_ld(jsonld.website(app.config.app.name, r.root + "/"))
        .json_ld(jsonld.organization(app.config.app.name, url=r.root + "/"))
    )
    return view("welcome", {"page_head": head})


async def node(r: Request) -> Response:
    """Which process served me? Used by the two-node integration tests."""
    del r
    return json_response(
        {"node": require_app("kanban").env.string("KANBAN_NODE", "node"), "pid": os.getpid()}
    )
