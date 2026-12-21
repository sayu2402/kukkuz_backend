from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from apps.staff.models import StaffIdentity

Role = StaffIdentity.Role
READ = frozenset({Role.OWNER, Role.MANAGER, Role.OPERATOR})
EDIT = frozenset({Role.OWNER, Role.OPERATOR})
OWNER = frozenset({Role.OWNER})
AUDIT = frozenset({Role.OWNER, Role.AUDITOR})


class CatalogPermission(BasePermission):
    def has_permission(self, request: Request, view) -> bool:
        user = request.user
        roles = (
            view.read_roles
            if request.method in {"GET", "HEAD", "OPTIONS"}
            else view.write_roles
        )
        return isinstance(user, StaffIdentity) and user.is_active and user.role in roles


def require_role(actor: StaffIdentity, roles: frozenset[str]) -> None:
    if actor.role not in roles:
        raise PermissionDenied
