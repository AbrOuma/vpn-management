from rest_framework.permissions import SAFE_METHODS, BasePermission


class IsAdminUser(BasePermission):
    """Admins can read. Changing anything needs a role that may write."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_staff:
            return False
        return request.method in SAFE_METHODS or user.can_write


class IsSuperAdmin(BasePermission):
    """Admin accounts are managed by super admins only, as in the dashboard."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_staff and user.is_superuser)


class IsAdminOrDeviceOwner(IsAdminUser):
    """Other accounts may read their own devices. The views limit the queryset."""

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated:
            return False
        if user.is_staff:
            return super().has_permission(request, view)
        return request.method in SAFE_METHODS
