"""Docs/API consistency: dotted ``karu.x`` names and ``Registrar.x`` / ``app.x`` resolve."""

from __future__ import annotations

import importlib
import inspect
import re
from pathlib import Path

import pytest

import karu
from karu import App, Registrar
from karu.rate import Limit, Throttle

pytestmark = pytest.mark.docs

DOCS = sorted((Path(karu.__file__).parent / "docs").glob("*.md"))
SKILLS = sorted((Path(karu.__file__).parent / "_starter_template" / ".agents").rglob("*.md"))
_SPAN = re.compile(r"`([^`\n]+)`")
_DOTTED = re.compile(r"^(karu(?:\.[A-Za-z_]\w*)+)(?:\(.*\))?$")
_MEMBER = re.compile(r"^(Registrar|registrar|app|r)\.([A-Za-z_]\w*)\b")

# Dotted names that are intentionally illustrative or typed as patterns, not importable API.
_IGNORED_DOTTED: frozenset[str] = frozenset(
    {"karu.runtime", "karu.event.queued_listener", "karu.broadcast.publish"}
)  # log name, job names


def _spans(path: Path) -> list[str]:
    return [m.group(1).strip() for m in _SPAN.finditer(path.read_text())]


def _resolve(dotted: str) -> bool:
    parts = dotted.split(".")
    for i in range(len(parts), 0, -1):
        try:
            obj = importlib.import_module(".".join(parts[:i]))
        except ImportError:
            continue
        for attr in parts[i:]:
            if not hasattr(obj, attr):
                try:
                    obj = importlib.import_module(f"{getattr(obj, '__name__', '')}.{attr}")
                except ImportError:
                    return False
            else:
                obj = getattr(obj, attr)
        return True
    return False


def _app_members() -> set[str]:
    names = {n for n, _ in inspect.getmembers(App)}
    names |= set(getattr(App, "__annotations__", {}))
    names |= set(App.__init__.__code__.co_names)
    src = inspect.getsource(importlib.import_module("karu.app"))
    names |= set(re.findall(r"self\.([A-Za-z_]\w*)\s*[:=]", src))
    return names


@pytest.mark.parametrize("path", DOCS + SKILLS, ids=lambda p: p.name)
def test_dotted_karu_names_resolve(path: Path) -> None:
    missing = []
    for span in _spans(path):
        m = _DOTTED.match(span)
        if m and m.group(1) not in _IGNORED_DOTTED and not _resolve(m.group(1)):
            missing.append(span)
    assert not missing, f"{path.name}: unresolved names {sorted(set(missing))}"


@pytest.mark.parametrize("path", DOCS + SKILLS, ids=lambda p: p.name)
def test_registrar_and_app_members_exist(path: Path) -> None:
    app_names = _app_members()
    missing = []
    for span in _spans(path):
        m = _MEMBER.match(span)
        if not m:
            continue
        owner, name = m.groups()
        if owner in ("Registrar", "registrar") and not hasattr(Registrar, name):
            if name not in {"problems", "env", "config"}:
                missing.append(span)
        elif owner == "app" and name not in app_names:
            missing.append(span)
    assert not missing, f"{path.name}: unknown members {sorted(set(missing))}"


def test_reason_codes_documented() -> None:
    from karu.web.reasons import REASON_CODES

    text = (Path(karu.__file__).parent / "docs" / "http-and-routing.md").read_text(encoding="utf-8")
    assert "X-Karu-Reason" in text
    for code in REASON_CODES:
        assert f"`{code}`" in text, code


@pytest.mark.parametrize("path", DOCS + SKILLS, ids=lambda p: p.name)
def test_rate_limit_members_exist(path: Path) -> None:
    owners = {"Limit": Limit, "Throttle": Throttle}
    used = re.findall(r"\b(Limit|Throttle)\.([a-z_]\w*)\b(?!\*)", path.read_text(encoding="utf-8"))
    missing = {f"{owner}.{name}" for owner, name in used if not hasattr(owners[owner], name)}
    assert not missing, f"{path.name}: unknown members {sorted(missing)}"
