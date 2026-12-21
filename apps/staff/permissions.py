from rest_framework.permissions import BasePermission
from rest_framework.request import Request

from .models import StaffIdentity


def is_staff_identity(request: Request) -> bool:
    return isinstance(request.user, StaffIdentity) and request.user.is_active


class IsStaffIdentity(BasePermission):
    def has_permission(self, request: Request, view) -> bool:
        return is_staff_identity(request)


class CanManageStaff(IsStaffIdentity):
    def has_permission(self, request: Request, view) -> bool:
        return super().has_permission(request, view) and request.user.role in {
            StaffIdentity.Role.OWNER,
            StaffIdentity.Role.MANAGER,
        }


class CanReadStaffAudit(IsStaffIdentity):
    def has_permission(self, request: Request, view) -> bool:
        return super().has_permission(request, view) and request.user.role in {
            StaffIdentity.Role.OWNER,
            StaffIdentity.Role.AUDITOR,
        }
