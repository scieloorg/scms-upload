from django.db.models import Q

from team.permissions import has_global_team_management_permission
from team.policies.scopes import get_team_management_scope_ids


def scope_contracts(user, queryset, action):
    """
    Filtra os contratos pelos periódicos ou empresas acessíveis na ação.
    """
    if has_global_team_management_permission(user):
        return queryset

    scope = get_team_management_scope_ids(user, queryset.model, action)

    return queryset.filter(
        Q(journal_id__in=scope["journal_list_ids"])
        | Q(company_id__in=scope["company_list_ids"])
    )
