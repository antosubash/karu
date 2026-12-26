"""The steps for push notifications in "Installable Apps", done to an app from `karu new --auth`."""

from __future__ import annotations

import re
import sys
import textwrap
from pathlib import Path

import pytest
from scaffolded_apps import cli, run

import karu
from karu.scaffold import scaffold_app

pytestmark = pytest.mark.docs

GUIDE = (Path(karu.__file__).parent / "docs" / "pwa.md").read_text(encoding="utf-8")

_TEST = """
from app.database.factories.user_factory import UserFactory
from app.notifications.order_shipped import OrderShipped

KEYS = {
    "p256dh": "BP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIg"
    "Dll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A8",
    "auth": "DGv6ra1nlYgDCS1FRnbzlw",
}


async def test_push(client):
    async with client.refresh_database():
        user = await UserFactory().create()
        body = {"endpoint": "https://push.example.net/1", "keys": KEYS}
        with client.as_browser(), client.acting_as(user):
            page = await client.get("/dashboard")
            assert "data-pwa-push hidden" in page.text
            assert 'data-push-url="/push-subscriptions"' in page.text
            token = {"X-XSRF-TOKEN": client.cookies["XSRF-TOKEN"]}
            answer = await client.post("/push-subscriptions", json=body, headers=token)
            answer.assert_no_content()
        assert await client.app.db.table("push_subscriptions").count() == 1
        with client.fake_push() as push:
            await client.app.notifications.send(user, OrderShipped())
            push.assert_pushed_to(user, lambda message: message.url == "/dashboard")
"""


def _replace(file: Path, old: str, new: str) -> None:
    text = file.read_text(encoding="utf-8")
    assert text.count(old) == 1, old
    file.write_text(text.replace(old, new), encoding="utf-8")


def test_the_steps_turn_push_on(tmp_path: Path) -> None:
    steps = GUIDE.split("\n## Push Notifications\n", 1)[1].split("The app doesn't start when", 1)[0]
    found = re.findall(r"```(?:python|html)\n(.*?)```", steps, re.DOTALL)
    options, route, button, notification = (textwrap.dedent(code) for code in found)
    app = scaffold_app("shop", dest_dir=tmp_path, auth=True, jinja=True)
    for name in (
        "app/bootstrap.py",
        "app/routes/web.py",
        "resources/views/pages/dashboard/index.html",
        "app/notifications/order_shipped.py",
    ):
        assert f"`{name}`" in steps

    bootstrap = app / "app/bootstrap.py"
    _, migrations, pwa, _ = (line.strip() for line in options.strip().splitlines())
    _replace(bootstrap, "migrations=MIGRATIONS,", migrations)
    _replace(bootstrap, 'pwa=PWA(start_url="/dashboard"),', pwa)
    imports = "from karu.notification import push_subscriptions_migration\nfrom karu.pwa import"
    _replace(bootstrap, "from karu.pwa import", imports)

    routes = app / "app/routes/web.py"
    _replace(
        routes,
        "from karu.routing import",
        "from karu.pwa import push_subscriptions\nfrom karu.routing import",
    )
    dashboard = '    router.get("/dashboard", dashboard.index).name("dashboard")\n'
    _replace(routes, dashboard, dashboard + textwrap.indent(route, "    "))
    _replace(app / "resources/views/pages/dashboard/index.html", "</h1>\n", f"</h1>\n{button}")
    folder = app / "app/notifications"
    folder.mkdir()
    (folder / "__init__.py").touch()
    (folder / "order_shipped.py").write_text(notification, encoding="utf-8")
    (app / "tests/feature/test_push.py").write_text(_TEST, encoding="utf-8")

    migrated = cli(app, "migrate")
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr
    assert "push_subscriptions" in migrated.stdout
    done = run([sys.executable, "-m", "pytest", "-q", "-p", "no:randomly"], app)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
