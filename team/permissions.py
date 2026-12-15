from django.contrib.auth import get_permission_codename
from django.contrib.auth.models import Permission

COLLECTION_SCOPE = "scope_collection"
JOURNAL_SCOPE = "scope_journal"
COMPANY_SCOPE = "scope_company"
MANAGE_TEAMS = "manage_all_teams"
CHANGE_GROUP_PERMISSION = "auth.change_group"
TEAM_SCOPES = (COLLECTION_SCOPE, JOURNAL_SCOPE, COMPANY_SCOPE)


def get_model_permission_code(model, action):
    """
    Retorna o código Django da permissão no formato <app>.<ação>_<modelo>.
    """
    codename = get_permission_codename(action, model._meta)

    return f"{model._meta.app_label}.{codename}"


def get_permissions_by_code():
    """
    Retorna os objetos Permission indexados pelo código completo do Django.
    """
    return {
        f"{permission.content_type.app_label}.{permission.codename}": permission
        for permission in Permission.objects.select_related("content_type")
    }


def get_permission_scope_codes(user, permission):
    """
    Retorna os códigos de escopo dos grupos que concedem a permissão.
    Quando nenhuma permissão é informada, considera todos os tipos de escopo.
    """
    if not user or not user.is_active:
        return set()

    if permission is None:
        return set(TEAM_SCOPES)

    app, code = permission.split(".")
    groups_with_permission = user.groups.filter(
        permissions__content_type__app_label=app,
        permissions__codename=code,
    )

    return set(
        filter_groups_with_team_scope(groups_with_permission).values_list(
            "permissions__codename", flat=True
        )
    )


def has_global_team_management_permission(user):
    """
    Indica se o usuário possui a permissão global de administrar equipes em
    toda a instância.
    """
    return bool(user and user.has_perm(f"team.{MANAGE_TEAMS}"))


def can_view_model_choices(user, model):
    """
    Indica se o usuário ativo pode consultar as opções do seletor do modelo.
    """
    return bool(
        user
        and user.is_active
        and (
            has_global_team_management_permission(user)
            or user.has_perm(get_model_permission_code(model, "view"))
        )
    )


def filter_groups_with_team_scope(queryset):
    """
    Filtra os grupos que possuem ao menos uma permissão de escopo de equipe.
    """
    return queryset.filter(
        permissions__content_type__app_label="team",
        permissions__codename__in=TEAM_SCOPES,
    )
