"""Teams, roles and permissions for Karu apps."""

from karu.orm import all_tenants as all_teams

from karu_teams.access import can, grant_role, revoke_role, roles_of, team_can
from karu_teams.current import InTeam, TeamOwned, as_team, current_team
from karu_teams.members import (
    LastOwnerError,
    Member,
    Membership,
    TeamError,
    TeamInUseError,
    add_member,
    assignable_roles,
    change_role,
    create_team,
    delete_team,
    is_member,
    leave_team,
    members_of,
    remove_member,
    rename_team,
    team_role,
    teams_of,
)
from karu_teams.models import Team
from karu_teams.package import TeamsPackage
from karu_teams.roles import Role

__all__ = [
    "InTeam",
    "LastOwnerError",
    "Member",
    "Membership",
    "Role",
    "Team",
    "TeamError",
    "TeamInUseError",
    "TeamOwned",
    "TeamsPackage",
    "add_member",
    "all_teams",
    "as_team",
    "assignable_roles",
    "can",
    "change_role",
    "create_team",
    "current_team",
    "delete_team",
    "grant_role",
    "is_member",
    "leave_team",
    "members_of",
    "remove_member",
    "rename_team",
    "revoke_role",
    "roles_of",
    "team_can",
    "team_role",
    "teams_of",
]
