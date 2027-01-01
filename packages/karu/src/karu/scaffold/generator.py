"""Wheel-bundled application scaffolding generator with strict path safety."""

from __future__ import annotations

import contextlib
import os
import re
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path

from karu.crypt.encrypter import generate_key
from karu.docs import ADDON_PACKAGES
from karu.scaffold._admin import USER_FILES_FROM_REACT, add_admin, readme_admin
from karu.scaffold._agents_record import record_agents
from karu.scaffold._api_template import API_TEMPLATE_FILES
from karu.scaffold._auth import AUTH_FILES_FROM_REACT, add_auth, readme_accounts
from karu.scaffold._common import (
    SKIP_NAMES,
    agents_tokens,
    env_example_content,
    env_file_content,
    karu_extras,
    readme_services,
    render_pyproject,
    walk_files,
)
from karu.scaffold._container import container_files
from karu.scaffold._ssr_template import SSR_TEMPLATE_FILES
from karu.scaffold._teams import add_teams, readme_teams
from karu.scaffold.source import resolve_karu_source, source_toml

__all__ = [
    "APP_NAME_RE",
    "GUIDE_PATHS",
    "REACT_SKILL",
    "app_replacements",
    "read_template",
    "scaffold_app",
]

APP_NAME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
_OWN_NAMES = frozenset({"karu", *ADDON_PACKAGES})

# What every kind of app starts with, copied from the full-stack template.
# The files a coding agent reads; ``agents:update`` refreshes these.
GUIDE_PATHS = (".agents", "AGENTS.md", "CLAUDE.md")
_SHARED_PATHS = (
    *GUIDE_PATHS,
    "app/actions",
    "app/commands",
    "app/database/__init__.py",
    "app/database/factories/__init__.py",
    "app/database/seeders",
    "app/events",
    "app/jobs",
    "app/listeners",
    "app/routes/__init__.py",
    "app/routes/channels.py",
    "app/services.py",
    "tests/test_standards.py",
)
REACT_SKILL = "inertia-frontend"


def _validate_name(name: str) -> str:
    if not isinstance(name, str) or not APP_NAME_RE.fullmatch(name):
        hint = (
            " To create an app in a specific directory, use: karu new <name> --dir=<parent>"
            if isinstance(name, str) and ("/" in name or "\\" in name)
            else ""
        )
        raise ValueError(
            f"Invalid app name {name!r}. Must start with a letter and contain only "
            f"letters, digits, hyphens, or underscores (max 64 chars).{hint}"
        )
    if re.sub(r"[-_]+", "-", name.lower()) in _OWN_NAMES:
        raise ValueError(f"The app can't be called {name!r}, like a package that it may install.")
    return name


def app_replacements(name: str, kind: str) -> dict[str, str]:
    """What the templates' ``{{...}}`` stand for in an app of this name and kind."""
    return {
        "{{app_name}}": name,
        "{{app_slug}}": name.lower().replace("-", "_"),
        "{{app_name_kebab}}": name.lower().replace("_", "-"),
        **agents_tokens(kind),
    }


def _write_env_file(env_path: Path, content: str, *, force: bool) -> None:
    flags = os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if force else os.O_EXCL)
    fd = os.open(env_path, flags, 0o600)
    with contextlib.suppress(OSError):
        os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def _fill_in(text: str, replacements: dict[str, str]) -> str:
    for token, value in replacements.items():
        text = text.replace(token, value)
    return text


def read_template(src: Traversable, replacements: dict[str, str]) -> str | bytes:
    """A template file's text with its ``{{...}}`` filled in, or its bytes if not text."""
    raw = src.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    return _fill_in(text, replacements)


def _copy_file(src: Traversable, dst: Path, replacements: dict[str, str]) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    content = read_template(src, replacements)
    if isinstance(content, bytes):
        dst.write_bytes(content)
    else:
        dst.write_text(content, encoding="utf-8")


def _copy_tree(
    src: Traversable,
    dst: Path,
    replacements: dict[str, str],
    *,
    skip: frozenset[str] = SKIP_NAMES,
) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    for source, relative in walk_files(src, skip=skip):
        _copy_file(source, dst / relative, replacements)


def _copy_paths(
    template_root: Traversable, target: Path, tokens: dict[str, str], paths: tuple[str, ...]
) -> None:
    for rel_path in paths:
        source = template_root.joinpath(*rel_path.split("/"))
        if source.is_dir():
            _copy_tree(source, target / rel_path, tokens, skip=SKIP_NAMES | {REACT_SKILL})
        else:
            _copy_file(source, target / rel_path, tokens)


def _write_template_files(
    dst: Path, template_files: dict[str, str], replacements: dict[str, str]
) -> None:
    for rel_path, content in template_files.items():
        out = dst / rel_path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_fill_in(content, replacements), encoding="utf-8")


def scaffold_app(
    name: str,
    *,
    dest_dir: Path | None = None,
    force: bool = False,
    api: bool = False,
    jinja: bool = False,
    ssr: bool = False,
    auth: bool = False,
    admin: bool = False,
    teams: bool = False,
    karu_source: str | None = "auto",
    db: str = "sqlite",
    redis: bool = False,
) -> Path:
    """Scaffold a new Karu application from the wheel-bundled starter template.

    ``karu_source`` picks where the app installs karu from (see
    :func:`karu.scaffold.source.resolve_karu_source`); ``auth`` adds sign-up, login, email
    verification and password reset; ``admin`` the panel of ``karu-contrib[admin]``; ``teams`` the
    teams, invitations and roles of ``karu-contrib[teams]`` (it needs ``auth``);
    ``db`` (``sqlite``/``postgres``) and ``redis`` choose the ``karu[...]`` extras and seed
    ``.env``. ``ssr`` is the old name of ``jinja``.
    """
    jinja = jinja or ssr
    if api and jinja:
        raise ValueError("Cannot combine --api and --jinja.")
    if api and teams:
        raise ValueError("Cannot combine --api and --teams: invitations need pages to open.")
    if api and auth:
        raise ValueError("Cannot combine --api and --auth: an API app has no login pages.")
    if teams and not auth:
        raise ValueError("--teams needs --auth: people sign in to make and join teams.")
    valid_name = _validate_name(name)
    extras = karu_extras(db, redis=redis)
    source = resolve_karu_source(karu_source)
    contrib_extras = [extra for extra, wanted in (("admin", admin), ("teams", teams)) if wanted]
    packages = (f"karu-contrib[{','.join(contrib_extras)}]",) if contrib_extras else ()
    source_packages = ("karu-contrib",) if contrib_extras else ()
    parent = (dest_dir if dest_dir is not None else Path.cwd()).resolve()
    target = (parent / valid_name).resolve()
    if target.parent != parent:
        raise ValueError(f"Target path escapes destination directory: {name!r}.")

    sources = source_toml(source, target, packages=source_packages)

    if target.exists():
        if not target.is_dir():
            raise FileExistsError(f"Target path already exists and is not a directory: {target}")
        if any(target.iterdir()) and not force:
            raise FileExistsError(
                f"Target directory is not empty: {target}. Pass --force to overwrite."
            )

    replacements = app_replacements(valid_name, "api" if api else "ssr" if jinja else "react")
    template_root = files("karu").joinpath("_starter_template")
    if not template_root.is_dir():
        raise FileNotFoundError("Bundled Karu starter template not found in package data.")
    if api or jinja:
        _copy_paths(template_root, target, replacements, _SHARED_PATHS)
    if api:
        _write_template_files(target, API_TEMPLATE_FILES, replacements)
        description = "{{app_name}} JSON API built with Karu"
    elif jinja:
        _write_template_files(target, SSR_TEMPLATE_FILES, replacements)
        if auth:
            _copy_paths(template_root, target, replacements, AUTH_FILES_FROM_REACT)
        description = "{{app_name}} Jinja2 app built with Karu"
    else:
        _copy_tree(template_root, target, replacements)
        description = "{{app_name}} built with Karu"
    if auth:
        add_auth(files("karu").joinpath("_auth_template"), target, react=not jinja)
    if admin:
        has_users = auth or not (api or jinja)
        if not has_users:
            _copy_paths(template_root, target, replacements, USER_FILES_FROM_REACT)
        add_admin(target, has_users=has_users, api=api)
    if teams:
        add_teams(target, react=not jinja, admin=admin)
    _write_template_files(target, container_files(frontend=not (api or jinja)), replacements)
    pyproject = render_pyproject(description, extras=extras, packages=packages, sources=sources)
    _write_template_files(target, {"pyproject.toml": pyproject}, replacements)
    # Settings an API app starts with on a developer's machine; production sets its own.
    extra = {"OPENAPI_ENABLED": "true"} if api else {}
    if db == "sqlite":
        # /ready only checks a database that the app has been told about.
        extra["DB_URL"] = "sqlite+aiosqlite:///storage/karu.db"
    example = target / ".env.example"
    example.write_text(
        env_example_content(
            example.read_text(encoding="utf-8"), valid_name, db=db, redis=redis, extra=extra
        ),
        encoding="utf-8",
    )
    with (target / "README.md").open("a", encoding="utf-8") as readme:
        if auth:
            readme.write(readme_accounts())
        if teams:
            readme.write(readme_teams(admin=admin))
        if admin:
            readme.write(readme_admin())
        readme.write(readme_services(valid_name, db=db, redis=redis))
    record_agents(target)
    env = env_file_content(valid_name, generate_key(), db=db, redis=redis, extra=extra)
    _write_env_file(target / ".env", env, force=force)
    return target
