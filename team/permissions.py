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



def filter_groups_with_team_scope(queryset):
    """
    Filtra os grupos que possuem ao menos uma permissão de escopo de equipe.
    """
    return queryset.filter(
        permissions__content_type__app_label="team",
        permissions__codename__in=TEAM_SCOPES,
    )
