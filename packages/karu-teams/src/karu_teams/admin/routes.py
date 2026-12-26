"""The addresses of the pages, below that of the panel."""

from __future__ import annotations

from karu.routing import Router

from karu_teams.admin import deletions, members, roles, teams


def team_routes(router: Router) -> None:
    router.get("/", teams.index).name("index")
    router.get("/{team}", teams.show).name("show")
    router.get("/{team}/edit", teams.edit).name("edit")
    router.post("/{team}/edit", teams.update).name("update")
    router.get("/{team}/delete", deletions.create).name("deletions.create")
    router.post("/{team}/delete", deletions.store).name("deletions.store")
    router.get("/{team}/members/new", members.create).name("members.create")
    router.post("/{team}/members/new", members.store).name("members.store")
    # The id of a user can be any text, so it isn't a part of the path.
    router.get("/{team}/members/edit", members.edit).name("members.edit")
    router.post("/{team}/members/edit", members.update).name("members.update")
    router.post("/{team}/members/remove", members.destroy).name("members.destroy")


def role_routes(router: Router) -> None:
    router.get("/", roles.index).name("index")
    router.get("/new", roles.create).name("create")
    router.post("/new", roles.store).name("store")
    router.get("/show", roles.show).name("show")
    router.post("/remove", roles.destroy).name("destroy")
