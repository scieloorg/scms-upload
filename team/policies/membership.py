from team.models import CollectionMembership, CompanyMembership, JournalMembership
from team.permissions import has_global_team_management_permission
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



def get_membership_institution_ids(scope, field):
    """
    Retorna os IDs das instituições gerenciáveis para o tipo de vínculo.
    """
    return scope[f"{field}_list_ids"]
