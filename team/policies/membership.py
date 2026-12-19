from django.contrib.auth.models import Permission

from team.models import CollectionMembership, CompanyMembership, JournalMembership
from team.permissions import (
    CHANGE_GROUP_PERMISSION,
    get_model_permission_code,
    has_global_team_management_permission,
)
from team.policies.company import get_company_ids_in_team_scope
from team.policies.scopes import get_team_management_scope_ids

MEMBERSHIP_MODELS = (CollectionMembership, JournalMembership, CompanyMembership)


def scope_memberships(user, queryset, action):
    """
    Filtra os vínculos de equipe acessíveis na ação.

    Contratos de uma empresa não ampliam seu acesso a equipes de
    periódicos. Equipes de periódicos podem acessar vínculos das empresas
    com contrato vigente dentro do escopo da ação.
    """
    if has_global_team_management_permission(user):
        return queryset

    model = queryset.model
    scope = get_team_management_scope_ids(user, model, action)
    field = model.institution_field
    ids = get_membership_institution_ids(scope, field)

    return queryset.filter(**{f"{field}_id__in": ids})


def get_membership_user_choices(user, queryset):
    """
    Retorna os usuários selecionáveis para um vínculo.

    Para gestores sem acesso global, exclui contas inativas, superusuários
    e pessoas com permissão para editar grupos.
    """
    if not user or not has_any_membership_write_permission(user):
        return queryset.none()

    if has_global_team_management_permission(user):
        return queryset

    app_label, codename = CHANGE_GROUP_PERMISSION.split(".")
    administrative_permissions = Permission.objects.filter(
        content_type__app_label=app_label, codename=codename
    )

    return (
        queryset.filter(is_active=True, is_superuser=False)
        .exclude(groups__permissions__in=administrative_permissions)
        .exclude(user_permissions__in=administrative_permissions)
    )


def get_membership_institution_ids(scope, field):
    """
    Retorna os IDs das instituições gerenciáveis para o tipo de vínculo.
    """
    if field == "company":
        return get_company_ids_in_team_scope(scope)

    return scope[f"{field}_list_ids"]


def has_any_membership_write_permission(user):
    """
    Indica se alguma permissão de criação ou edição de vínculo foi concedida.
    """
    return any(
        user.has_perm(get_model_permission_code(model, action))
        for model in MEMBERSHIP_MODELS
        for action in ("add", "change")
    )
