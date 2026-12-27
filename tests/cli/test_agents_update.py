"""``karu agents:update`` brings an app's guides up to the installed Karu."""

from __future__ import annotations

from importlib.resources.abc import Traversable
from pathlib import Path

import pytest
from click.testing import CliRunner

from karu.cli import main
from karu.scaffold import guides
from karu.scaffold._agents_record import record_agents
from karu.scaffold.generator import scaffold_app
from karu.scaffold.guides import update_guides

SKILL = ".agents/skills/building-modules/SKILL.md"


def _app(tmp_path: Path, kind: str) -> Path:
    return scaffold_app(
        "My-Shop", dest_dir=tmp_path, api=kind == "api", jinja=kind == "ssr", karu_source=None
    )


@pytest.mark.parametrize("kind", ["react", "ssr", "api"])
def test_a_new_app_has_nothing_to_update(tmp_path: Path, kind: str) -> None:
    assert update_guides(_app(tmp_path, kind)) == []


def test_old_and_missing_skills_are_written_and_agents_md_is_kept(tmp_path: Path) -> None:
    app = _app(tmp_path, "api")
    shipped = (app / SKILL).read_text(encoding="utf-8")
    (app / SKILL).write_text("old", encoding="utf-8")
    (app / "CLAUDE.md").unlink()
    (app / "AGENTS.md").write_text("# My-Shop\n\nOur own rules.\n", encoding="utf-8")
    own = app / ".agents/skills/our-skill/SKILL.md"
    own.parent.mkdir()
    own.write_text("ours", encoding="utf-8")

    changes = update_guides(app)

    assert sorted(changes) == [
        ("Added", "CLAUDE.md"),
        ("Updated", SKILL),
        ("Wrote", "AGENTS.md.new"),
    ]
    assert (app / SKILL).read_text(encoding="utf-8") == shipped
    assert own.read_text(encoding="utf-8") == "ours"
    assert "Our own rules." in (app / "AGENTS.md").read_text(encoding="utf-8")
    new = (app / "AGENTS.md.new").read_text(encoding="utf-8")
    assert new.startswith("# My-Shop\n")
    assert "{{" not in new


def test_force_replaces_agents_md_and_removes_the_pending_copy(tmp_path: Path) -> None:
    app = _app(tmp_path, "ssr")
    shipped = (app / "AGENTS.md").read_text(encoding="utf-8")
    (app / "AGENTS.md").write_text("# My-Shop\n", encoding="utf-8")
    update_guides(app)

    assert update_guides(app, force=True) == [("Updated", "AGENTS.md")]

    assert (app / "AGENTS.md").read_text(encoding="utf-8") == shipped
    assert not (app / "AGENTS.md.new").exists()
    assert update_guides(app) == []


def test_a_react_app_gets_the_react_skill(tmp_path: Path) -> None:
    app = _app(tmp_path, "react")
    (app / ".agents/skills/inertia-frontend/SKILL.md").unlink()

    assert update_guides(app) == [("Added", ".agents/skills/inertia-frontend/SKILL.md")]


def test_outside_a_karu_app_nothing_is_written(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "other"\n', encoding="utf-8")

    with pytest.raises(ValueError, match="Karu app"):
        update_guides(tmp_path)

    assert [path.name for path in tmp_path.iterdir()] == ["pyproject.toml"]


def test_an_api_app_with_templates_stays_an_api_app(tmp_path: Path) -> None:
    app = _app(tmp_path, "api")
    (app / "resources/views/mail").mkdir(parents=True)

    assert update_guides(app) == []


def test_a_package_that_uses_karu_is_not_an_app(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "karu-thing"\ndependencies = ["Karu[db]>=0.0.4"]\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Karu app"):
        update_guides(tmp_path)


def test_the_command_keeps_agents_md_until_it_is_forced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, "api")
    (app / "AGENTS.md").write_text("# My-Shop\n", encoding="utf-8")
    monkeypatch.chdir(app)
    runner = CliRunner()

    first = runner.invoke(main, ["agents:update"])
    second = runner.invoke(main, ["agents:update"])
    forced = runner.invoke(main, ["agents:update", "--force"])

    assert "Wrote AGENTS.md.new" in first.output
    assert "Wrote" not in second.output
    assert "was kept" in second.output
    assert "Updated AGENTS.md" in forced.output
    assert [first.exit_code, second.exit_code, forced.exit_code] == [0, 0, 0]

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(main, ["agents:update"]).exit_code == 1


def test_line_endings_of_the_templates_do_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _app(tmp_path, "api")
    read = guides.read_template

    def crlf(src: Traversable, replacements: dict[str, str]) -> str | bytes:
        content = read(src, replacements)
        assert isinstance(content, str)
        return content.replace("\n", "\r\n")

    monkeypatch.setattr(guides, "read_template", crlf)

    assert update_guides(app) == []


def test_an_agents_md_that_nobody_changed_is_replaced(tmp_path: Path) -> None:
    app = _app(tmp_path, "api")
    shipped = (app / "AGENTS.md").read_bytes()
    (app / "AGENTS.md").write_bytes(b"# My-Shop\n\nAs an older Karu wrote it.\n")
    record_agents(app)

    assert update_guides(app) == [("Updated", "AGENTS.md")]
    assert (app / "AGENTS.md").read_bytes() == shipped
    assert not (app / "AGENTS.md.new").exists()
    assert update_guides(app) == []
