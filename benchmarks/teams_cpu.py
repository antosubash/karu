"""Measure latency of karu-teams permission checks and member/invitation queries.

    uv run python benchmarks/teams_cpu.py
    uv run python benchmarks/teams_cpu.py --save before.json
    uv run python benchmarks/teams_cpu.py --compare before.json

Uses a temporary SQLite database by default, or ``--db-url`` for PostgreSQL.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from karu import App, Options, dates, db, orm
from karu.auth import ModelUsers, allows
from karu.config import read_testing_env
from karu.crypt import generate_key
from karu.migrate import Migration, Migrator
from karu.schema import Blueprint, Schema
from karu_teams import (
    Role,
    Team,
    TeamsPackage,
    as_team,
    can,
    grant_role,
    invitations_of,
    members_of,
    roles_of,
    team_can,
    team_role,
    teams_of,
)
from karu_teams.migrations import MIGRATIONS as TEAMS_MIGRATIONS


class _Base(orm.Model, DeclarativeBase):
    pass


class _User(orm.Timestamps, _Base):
    __tablename__ = "bench_teams_users"

    id: Mapped[int] = mapped_column(primary_key=True, init=False)
    name: Mapped[str]
    email: Mapped[str]
    password: Mapped[str] = mapped_column(info=orm.HIDDEN, default="x")
    remember_token_hash: Mapped[str | None] = mapped_column(info=orm.HIDDEN, default=None)

    def auth_id(self) -> int:
        return self.id

    def auth_password(self) -> str:
        return self.password

    def remember_token(self) -> str | None:
        return self.remember_token_hash

    def set_remember_token(self, token: str | None) -> None:
        self.remember_token_hash = token


async def _create_users(schema: Schema) -> None:
    def _define(t: Blueprint) -> None:
        t.id()
        t.string("name")
        t.string("email").unique()
        t.string("password")
        t.string("remember_token_hash").nullable()
        t.timestamps_tz()

    await schema.create("bench_teams_users", _define)


async def _median_us(fn: Callable[[], Awaitable[Any]], *, iterations: int) -> float:
    await fn()
    samples: list[float] = []
    for _ in range(iterations):
        t0 = time.perf_counter_ns()
        await fn()
        samples.append((time.perf_counter_ns() - t0) / 1000.0)
    return statistics.median(samples)


async def measure(
    db_url: str,
    *,
    teams: int = 100,
    members_in_team: int = 100,
    iterations: int = 30,
) -> dict[str, float]:
    """Measure karu-teams role, membership, and invitation queries in microseconds."""
    env = read_testing_env(
        {
            "APP_ENV": "production",
            "APP_KEY": generate_key(),
            "DB_URL": db_url,
            "LOG_LEVEL": "error",
        }
    )
    pkg = TeamsPackage(
        roles=(Role("staff", "app:operate"), Role("editor", "pages:edit")),
        team_roles=(
            Role("member", "projects:read"),
            Role("admin", "projects:read", "projects:write", "members:manage"),
        ),
    )
    opts = Options(
        env=env,
        packages=(pkg,),
        users=ModelUsers(_User, remember_token_col="remember_token_hash"),  # noqa: S106
        migrations=(Migration(name="m1_bench_teams_users", up=_create_users),),
    )
    app = App(opts)
    async with app, app.scope():
        await Migrator(app.db, (*opts.migrations, *TEAMS_MIGRATIONS)).run()
        now = dates.now()
        async with db.session() as session:
            ada = _User(name="Ada", email="ada@example.com")
            session.add(ada)
            extra_users = [
                _User(name=f"Member {i}", email=f"member{i}@example.com")
                for i in range(1, members_in_team)
            ]
            session.add_all(extra_users)
            await session.flush()

        await grant_role(ada, "staff")
        team_rows = [
            {
                "id": f"01JBENCH{i:018d}",
                "name": f"Team {i}",
                "slug": f"team-{i}",
                "created_at": now,
            }
            for i in range(teams)
        ]
        for start in range(0, teams, 500):
            await app.db.table("teams").insert_many(team_rows[start : start + 500])

        ada_created = ada.created_at.isoformat() if ada.created_at else None
        member_rows = [
            {
                "team_id": f"01JBENCH{i:018d}",
                "user_id": str(ada.id),
                "account_created_at": ada_created,
                "role": "admin",
                "joined_at": now,
            }
            for i in range(min(teams, 25))
        ]
        for user in extra_users:
            member_rows.append(
                {
                    "team_id": f"01JBENCH{0:018d}",
                    "user_id": str(user.id),
                    "account_created_at": (
                        user.created_at.isoformat() if user.created_at else None
                    ),
                    "role": "member",
                    "joined_at": now,
                }
            )
        for start in range(0, len(member_rows), 500):
            await app.db.table("teams_members").insert_many(member_rows[start : start + 500])

        inv_rows = [
            {
                "id": f"01JINVIT{i:018d}",
                "team_id": f"01JBENCH{0:018d}",
                "email": f"invitee{i}@example.com",
                "role": "member",
                "token_hash": f"{i:064x}",
                "invited_by": str(ada.id),
                "inviter_created_at": ada_created,
                "expires_at": now,
                "created_at": now,
            }
            for i in range(25)
        ]
        await app.db.table("teams_invitations").insert_many(inv_rows)

        async with db.session(read_only=True) as session:
            team0 = await session.get(Team, f"01JBENCH{0:018d}")
            if team0 is None:
                raise RuntimeError("Benchmark team0 missing")

        can_op = can("app:operate")
        t_can_w = team_can("projects:write")

        async def _team_can_check() -> bool:
            async with as_team(team0):
                return await allows(t_can_w, user=ada)

        return {
            "can_app_role_us": await _median_us(
                lambda: allows(can_op, user=ada), iterations=iterations
            ),
            "roles_of_us": await _median_us(lambda: roles_of(ada), iterations=iterations),
            "team_role_us": await _median_us(lambda: team_role(team0, ada), iterations=iterations),
            "team_can_us": await _median_us(_team_can_check, iterations=iterations),
            "teams_of_us": await _median_us(lambda: teams_of(ada), iterations=iterations),
            "members_of_us": await _median_us(lambda: members_of(team0), iterations=iterations),
            "invitations_of_us": await _median_us(
                lambda: invitations_of(team0), iterations=iterations
            ),
        }


def report(results: dict[str, float], before: dict[str, float]) -> str:
    header = f"{'Benchmark':24}{'us/op':>12}" + (f"{'before':>12}{'change':>10}" if before else "")
    lines = [header, "-" * len(header)]
    for name, value in results.items():
        line = f"{name:24}{value:12.1f}"
        if name in before and before[name] != 0:
            line += f"{before[name]:12.1f}{(value / before[name] - 1) * 100:+9.1f}%"
        lines.append(line)
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--db-url", help="e.g. postgresql://user:secret@localhost/scratch")
    parser.add_argument("--teams", type=int, default=100)
    parser.add_argument("--members", type=int, default=100)
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--save", type=Path, help="write the results to this JSON file")
    parser.add_argument("--compare", type=Path, help="show the change since this saved file")
    options = parser.parse_args()
    before = json.loads(options.compare.read_text()) if options.compare else {}
    with tempfile.TemporaryDirectory() as folder:
        results = asyncio.run(
            measure(
                options.db_url or f"sqlite:///{folder}/teams_bench.db",
                teams=options.teams,
                members_in_team=options.members,
                iterations=options.iterations,
            )
        )
    print(report(results, before))
    if options.save:
        options.save.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__":
    main()
