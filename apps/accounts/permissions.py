from rest_framework.permissions import BasePermission

from .services.identity import is_customer


class IsCustomer(BasePermission):
    def has_permission(self, request, view):
        return is_customer(request.user)
