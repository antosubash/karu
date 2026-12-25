"""The "Build Login" guide: what it says about `karu new --auth` is so in the apps it makes."""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

import pytest
from scaffolded_apps import run

import karu
from karu.scaffold import scaffold_app

pytestmark = pytest.mark.docs

GUIDE = (Path(karu.__file__).parent / "docs" / "authentication.md").read_text(encoding="utf-8")


def _files(app: Path) -> dict[str, str]:
    return {
        path.relative_to(app).as_posix(): path.read_text(encoding="utf-8")
        for path in app.rglob("*")
        if path.is_file() and path.name != ".env"  # it has a new APP_KEY each time
    }


@pytest.mark.parametrize("ssr", [False, True], ids=["react", "ssr"])
def test_the_guide_names_files_and_code_that_the_app_has(tmp_path: Path, ssr: bool) -> None:
    app = scaffold_app("demo", dest_dir=tmp_path, auth=True, jinja=ssr)
    table = GUIDE.split("## What is where", 1)[1].split("\n\n`tests/feature/`", 1)[0]
    named = re.findall(r"`(app/[\w/]+\.py)`", table)
    assert len(named) == 10
    assert [name for name in named if not (app / name).is_file()] == []

    member_routes = GUIDE.split("```python\n", 1)[1].split('    router.resource("notes"', 1)[0]
    assert member_routes in (app / "app/routes/web.py").read_text(encoding="utf-8")


@pytest.mark.skipif(not (shutil.which("diff") and shutil.which("patch")), reason="needs patch")
@pytest.mark.parametrize("kind", ["", " --jinja"], ids=["react", "ssr"])
def test_the_commands_add_the_login_to_an_existing_app(tmp_path: Path, kind: str) -> None:
    app = scaffold_app("my-app", dest_dir=tmp_path, jinja=bool(kind))
    (app / "app/handlers/notes.py").write_text('"""Mine."""\n', encoding="utf-8")
    commands = GUIDE.split("## Add it to an existing app", 1)[1].split("```bash\n", 1)[1]
    script = commands.split("```", 1)[0]
    karu_command = f"'{sys.executable}' -c 'from karu.cli import main; main()'"
    script = script.replace("uv run karu", karu_command).replace("--no-git", f"--no-git{kind}")

    done = run(["sh", "-c", f"set -x\n{script}"], app)

    assert done.returncode == 0, done.stdout + done.stderr
    expected = _files(tmp_path / "login/with/my-app")
    assert "app/routes/auth.py" in expected
    assert _files(app) == expected | {"app/handlers/notes.py": '"""Mine."""\n'}
