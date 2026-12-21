"""Round-5 DX fixes for Vite: HMR base (classroom#1) and manifest reload (classroom#13)."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from karu.vite import Vite

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = REPO_ROOT / "packages" / "karu" / "src" / "karu" / "_starter_template"


def _vite(tmp_path: Path, hot: str, build_dir: str = "build") -> Vite:
    (tmp_path / "hot").write_text(hot + "\n", encoding="utf-8")
    return Vite(tmp_path, app_env="local", build_dir=build_dir)


@pytest.mark.parametrize(
    ("hot", "base"),
    [
        # Bare origin (older hot-file plugin): the dev server serves under Vite's base, which
        # Karu's scaffold sets to the build dir.
        ("http://127.0.0.1:5173", "http://127.0.0.1:5173/build"),
        # Explicit base written by the current plugin (origin + server base).
        ("http://127.0.0.1:8123/build/", "http://127.0.0.1:8123/build"),
        ("http://[::1]:5173/", "http://[::1]:5173"),
        ("https://vite.test/assets/", "https://vite.test/assets"),
    ],
)
def test_hmr_tags_join_the_dev_server_base(tmp_path: Path, hot: str, base: str) -> None:
    vite = _vite(tmp_path, hot)
    tags = str(vite.tags("resources/js/app.tsx"))
    assert f'src="{base}/@vite/client"' in tags
    assert f'src="{base}/resources/js/app.tsx"' in tags
    assert f'from "{base}/@react-refresh"' in str(vite.react_refresh())


def test_hmr_bare_origin_uses_custom_build_dir(tmp_path: Path) -> None:
    vite = _vite(tmp_path, "http://localhost:5173", build_dir="dist")
    assert 'src="http://localhost:5173/dist/@vite/client"' in str(vite.tags("a.ts"))


def test_production_manifest_reloads_when_the_file_changes(tmp_path: Path) -> None:
    manifest = tmp_path / "build" / "manifest.json"
    manifest.parent.mkdir()
    manifest.write_text(json.dumps({"a.ts": {"file": "assets/a-1.js", "isEntry": True}}))
    vite = Vite(tmp_path, app_env="production")
    first_version = vite.version()
    assert "assets/a-1.js" in str(vite.tags("a.ts"))

    manifest.write_text(json.dumps({"a.ts": {"file": "assets/a-22.js", "isEntry": True}}))
    stat = manifest.stat()
    os.utime(manifest, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
    assert "assets/a-22.js" in str(vite.tags("a.ts"))
    assert vite.version() != first_version


def test_scaffold_vite_config_writes_base_and_real_port_to_hot_file() -> None:
    for cfg in (REPO_ROOT / "starter" / "vite.config.ts", TEMPLATE / "vite.config.ts"):
        text = cfg.read_text(encoding="utf-8")
        assert 'origin: "http://127.0.0.1:5173"' not in text  # port no longer hard-coded
        assert "server.config.base" in text
        assert "__karu_vite_dev_origin__" in text


def test_scaffold_ships_inertia_error_types() -> None:
    for root in (REPO_ROOT / "starter", TEMPLATE):
        dts = (root / "resources" / "js" / "global.d.ts").read_text(encoding="utf-8")
        assert 'declare module "@inertiajs/core"' in dts
        assert "errorValueType: string[]" in dts
        pkg = json.loads((root / "package.json").read_text(encoding="utf-8"))
        assert "@inertiajs/core" in pkg["dependencies"]
