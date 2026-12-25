"""``make:model User`` writes a user that can sign in."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from scaffolded_apps import assert_checks_pass, cli

from karu.scaffold import scaffold_app

pytestmark = pytest.mark.timeout(600)

_TEST = """from karu.auth import ModelUsers
from karu.testing import TestClient

from app.database.factories.user_factory import UserFactory
from app.models import User


async def test_a_made_user_can_sign_in(client: TestClient) -> None:
    async with client.refresh_database():
        hashed = await client.app.hasher.make("secret")
        user = await UserFactory().create(email="Ada@Example.com", password=hashed)
        users = ModelUsers(User, remember_token_col="remember_token_hash")
        assert await users.find_by_email("ada@example.com") is not None
        assert user.has_verified_email()
        assert not (await UserFactory().unverified().create()).has_verified_email()
"""


def _methods(path: Path) -> dict[str, str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "User")
    return {n.name: ast.dump(n) for n in cls.body if isinstance(n, ast.FunctionDef)}


def test_make_model_user_writes_a_user_that_can_sign_in(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=True)
    fields = ("name:string", "email:string", "password:string", "is_staff")
    done = cli(target, "make:model", "User", *fields, "-m", "-f")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ModelUsers(User" in done.stdout

    model = (target / "app/models/user.py").read_text(encoding="utf-8")
    assert model.count("    email:") == 1 and "is_staff: Mapped[bool]" in model
    assert "password: Mapped[str] = mapped_column(String(255), info=orm.HIDDEN)" in model
    assert "String(64), info=orm.HIDDEN, default=None" in model
    migration = next((target / "app/database/migrations").glob("*_create_users.py")).read_text()
    assert 't.string("email", 255).unique()' in migration
    assert 't.string("remember_token_hash", 64).nullable()' in migration

    (target / "tests/feature/test_user_model.py").write_text(_TEST, encoding="utf-8")
    assert_checks_pass(target)

    # The same methods as in the login that `karu new --auth` writes.
    ready = scaffold_app("ready", dest_dir=tmp_path, ssr=True, auth=True)
    assert _methods(target / "app/models/user.py") == _methods(ready / "app/models/user.py")


@pytest.mark.parametrize(
    ("field", "advice"),
    [
        ("email:string?", "email:string already"),
        ("remember_token:string?", "the login uses that name"),
        ("auth_id:int", "the login uses that name"),
        ("validates", "the login uses that name"),
        ("email:Team", "the login uses that name"),
    ],
)
def test_make_model_user_refuses_what_would_break_the_login(
    tmp_path: Path, field: str, advice: str
) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=True)
    assert cli(target, "make:model", "Team").returncode == 0
    done = cli(target, "make:model", "User", field)
    assert done.returncode == 1
    assert advice in " ".join((done.stdout + done.stderr).split())
    assert not (target / "app/models/user.py").exists()


def test_a_user_factory_says_which_parent_it_needs(tmp_path: Path) -> None:
    target = scaffold_app("demo", dest_dir=tmp_path, ssr=True)
    assert cli(target, "make:model", "Team").returncode == 0
    assert cli(target, "make:model", "User", "team:Team", "-f").returncode == 0
    factory = (target / "app/database/factories/user_factory.py").read_text(encoding="utf-8")
    assert "``create()`` needs team_id." in factory
