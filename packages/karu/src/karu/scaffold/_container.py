"""The ``Dockerfile`` and ``.dockerignore`` that ``karu new`` writes."""

from __future__ import annotations

__all__ = ["container_files"]

# What must not reach an image: secrets, this machine's installs and builds, and local data.
_DOCKERIGNORE = """\
# Secrets: give the container its settings as environment variables.
**/.env
**/.env.*
**/*.env
**/.envrc
!.env.example

.git
**/.venv
**/__pycache__
**/*.py[cod]
**/.pytest_cache
**/.ruff_cache
**/node_modules
public/build
public/hot
build
storage
"""

_ASSETS_STAGE = """\
FROM node:22-trixie-slim AS assets
WORKDIR /app
RUN npm install --global --no-update-notifier pnpm@10
COPY package.json pnpm-lock.yaml* pnpm-workspace.yaml* ./
RUN pnpm install
COPY . .
RUN pnpm run build

"""

_DOCKERFILE = """\
# The image of {{app_name}}. See "Containers" in Karu's deployment guide.
#
#   docker build -t {{app_name_kebab}} .
#   docker run --env-file production.env {{app_name_kebab}} python main.py migrate
#   docker run --env-file production.env -p 8000:8000 {{app_name_kebab}}

%ASSETS%FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim AS dependencies
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
# An app that installs karu from a git address needs git to fetch it.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends git
# uv.lock* also builds an app that has no lock file yet; commit one to pin what you deploy.
COPY pyproject.toml uv.lock* ./
RUN uv sync --no-dev

FROM python:3.13-slim-trixie
WORKDIR /app
RUN useradd --system app && mkdir storage && chown app storage
COPY --from=dependencies /app/.venv .venv
COPY . .
%COPY_ASSETS%ENV PATH=/app/.venv/bin:$PATH
USER app
EXPOSE 8000
CMD ["python", "main.py", "serve", "--host", "0.0.0.0"]
"""


def container_files(*, frontend: bool) -> dict[str, str]:
    """The files by name. ``frontend`` adds the stage that builds the Vite assets."""
    copy_assets = "COPY --from=assets /app/public/build public/build\n" if frontend else ""
    dockerfile = _DOCKERFILE.replace("%ASSETS%", _ASSETS_STAGE if frontend else "")
    return {
        "Dockerfile": dockerfile.replace("%COPY_ASSETS%", copy_assets),
        ".dockerignore": _DOCKERIGNORE,
    }
