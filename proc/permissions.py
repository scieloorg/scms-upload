from django.contrib.auth import get_user_model
from wagtail.permission_policies.base import BasePermissionPolicy


def can_manage_problem_reports(user):
    """Indica se um superusuário ativo pode administrar relatórios de problemas."""
    return bool(user.is_authenticated and user.is_active and user.is_superuser)


class ProblemReportPermissionPolicy(BasePermissionPolicy):
    """
    Relatórios de problemas são exclusivos de administradores: só
    superusuários ativos veem o menu, a lista, o detalhe, o download e
    podem gerar ou apagar relatórios.
    """

    def user_has_permission(self, user, action):
        return can_manage_problem_reports(user)

    def user_has_any_permission(self, user, actions):
        return self.user_has_permission(user, None)

    def users_with_any_permission(self, actions):
        return get_user_model().objects.filter(is_active=True, is_superuser=True)

    def users_with_permission(self, action):
        return self.users_with_any_permission([action])
