"""resource() and singleton() refuse what they used to drop without a word."""

from __future__ import annotations

from typing import Any

import pytest

from karu.routing import Router
from karu.web import Request, Response


async def _ok(request: Request) -> Response:
    return Response()


class IndexOnly:
    async def index(self, request: Request) -> Response:
        return Response()


def test_every_selected_action_needs_a_handler() -> None:
    router = Router()
    with pytest.raises(ValueError, match=r"create, store, show, edit, update, destroy.*only="):
        router.resource("posts", IndexOnly())
    with pytest.raises(ValueError, match="no handler for create"):
        router.resource("posts", IndexOnly(), except_=["store", "show", "edit"])
    with pytest.raises(ValueError, match="Singleton 'profile' has no handler for create"):
        router.singleton("profile", {"show": _ok})
    assert router.routes == ()


def test_only_and_except_say_which_actions_are_wanted() -> None:
    router = Router()
    assert len(router.resource("posts", IndexOnly(), only=["index"])) == 1
    others = ["create", "store", "show", "edit", "update", "destroy"]
    assert len(router.resource("notes", IndexOnly(), except_=others)) == 1


@pytest.mark.parametrize(
    ("target", "options", "message"),
    [
        (IndexOnly(), {"only": ["indx"]}, "only= names indx"),
        (IndexOnly(), {"except_": ["destory"]}, "except_= names destory"),
        (IndexOnly(), {"only": ["index"], "except_": ["show"]}, "not both"),
        (
            IndexOnly(),
            {"only": ["index"], "middleware": {"destory": _ok}},
            "middleware= names destory",
        ),
        ({"index": _ok, "shwo": _ok}, {"only": ["index"]}, "target names shwo"),
        (IndexOnly(), {"only": ["index"], "parameter": {"post": "slug"}}, "parameter= names post"),
    ],
)
def test_a_misspelled_name_is_refused(target: Any, options: dict[str, Any], message: str) -> None:
    router = Router()
    with pytest.raises(ValueError, match=message):
        router.resource("posts", target, **options)
    assert router.routes == ()


def test_a_singleton_has_no_index() -> None:
    with pytest.raises(ValueError, match="only= names index"):
        Router().singleton("profile", IndexOnly(), only=["index"])


def test_a_group_registers_resources_under_its_prefix_and_name() -> None:
    router = Router()
    teams = router.prefix("/teams/{team}").name("teams.")
    listed = teams.resource("posts", IndexOnly(), only=["index"])
    shown = teams.singleton("profile", {"show": _ok}, only=["show"])
    assert [(route.uri, route.route_name) for route in (*listed, *shown)] == [
        ("/teams/{team}/posts", "teams.posts.index"),
        ("/teams/{team}/profile", "teams.profile.show"),
    ]
    assert len(router.routes) == 2
