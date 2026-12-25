"""An admin panel for Karu apps."""

from karu_admin.access import is_member
from karu_admin.extensions import AdminPages, page
from karu_admin.history import record_change
from karu_admin.models import AdminMember
from karu_admin.package import AdminPackage
from karu_admin.resources import Resource
from karu_admin.rules import anyone
from karu_admin.tenants import in_tenant
from karu_admin.uploads import Upload

__all__ = [
    "AdminMember",
    "AdminPackage",
    "AdminPages",
    "Resource",
    "Upload",
    "anyone",
    "in_tenant",
    "is_member",
    "page",
    "record_change",
]
