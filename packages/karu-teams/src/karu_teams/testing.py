"""Checks for the tests of an app with teams."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import sqlalchemy as sa
from sqlalchemy.exc import NoReferenceError
from sqlalchemy.orm import DeclarativeBase

from karu_teams.current import TeamOwned
from karu_teams.models import Team

__all__ = ["contract_team_models"]


def contract_team_models(*bases: type[DeclarativeBase], exempt: Collection[type[Any]] = ()) -> None:
    """Verify that every model with rows of a team is ``TeamOwned``.

    Pass the ``Base`` of your models, and import all of them first. It fails for a model that has
    a ``team_id``, or a foreign key to a team or to a record of one, without the mixin. Name those
    that all teams may see in ``exempt``. Tables without a model, such as the one between two
    models, aren't checked.
    """
    models = [mapper.class_ for base in bases for mapper in base.registry.mappers]
    if not any(issubclass(model, TeamOwned) for model in models):
        raise AssertionError("None of these models is TeamOwned. Are all of them imported?")
    of_teams = {sa.inspect(model).local_table for model in models if issubclass(model, TeamOwned)}
    problems = [
        f"{model.__name__} {why}"
        for model in models
        if model not in exempt and not issubclass(model, TeamOwned)
        if (why := _why_owned(model, of_teams))
    ]
    if problems:
        raise AssertionError(
            "These models may belong to a team, but every team sees all their rows. Add TeamOwned "
            "to them, or name them in exempt=:\n- " + "\n- ".join(sorted(problems))
        )


def _why_owned(model: type[Any], of_teams: set[Any]) -> str | None:
    """Return what says that the rows of a model belong to a team."""
    for column in sa.inspect(model).columns:
        if column.name == "team_id":
            return "has a team_id"
        for key in column.foreign_keys:
            try:
                table = key.column.table
            except NoReferenceError:  # the app has no model for that table
                parts = key.target_fullname.split(".")  # "teams.id", or only "teams"
                if parts[max(len(parts) - 2, 0)] == Team.__tablename__:
                    return f"refers to a team with {column.name}"
                continue
            if table is Team.__table__:
                return f"refers to a team with {column.name}"
            if table in of_teams:
                return f"refers to {table.name}, which belong to a team, with {column.name}"
    return None
