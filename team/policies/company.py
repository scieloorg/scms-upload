from django.apps import apps

from team.permissions import (
    can_view_model_choices,
    has_global_team_management_permission,
)
from team.policies.scopes import get_team_management_scope_ids
from team.querysets import get_company_ids_under_contracts


def scope_companies(user, queryset, action):
    """
    Filtra as empresas acessíveis para a ação informada.
    """
    if has_global_team_management_permission(user):
        return queryset

    scope = get_team_management_scope_ids(user, queryset.model, action)

    if can_access_all_companies(user, scope, action):
        return queryset

    return queryset.filter(pk__in=get_company_ids_in_team_scope(scope))


def get_selectable_companies(user, queryset):
    """
    Retorna as empresas disponíveis em filtros e seletores.
    """
    if not can_view_model_choices(user, queryset.model):
        return queryset.none()

    return scope_companies(user, queryset, "view")


def get_company_ids_in_team_scope(scope):
    """
    Retorna os IDs das empresas do escopo informado e das que têm contrato
    vigente com seus periódicos.
    """
    associated_companies = get_company_ids_under_contracts(scope["journal_list_ids"])

    return set(scope["company_list_ids"]).union(associated_companies)


def can_access_all_companies(user, scope, action):
    """
    Indica se a ação permite acessar todas as empresas.

    O escopo de coleção permite acesso amplo. Na leitura, o escopo de
    periódico também permite acesso amplo quando há escopo para criar
    contratos.
    """
    if scope["collection_list_ids"]:
        return True

    if action != "view" or not scope["journal_list_ids"]:
        return False

    contract_model = apps.get_model("team", "JournalCompanyContract")
    contract_scope = get_team_management_scope_ids(user, contract_model, "add")

    return bool(contract_scope["journal_list_ids"])
