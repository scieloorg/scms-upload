from django.db.models import Q

from team.permissions import (
    COLLECTION_SCOPE,
    COMPANY_SCOPE,
    JOURNAL_SCOPE,
    get_model_permission_code,
    get_permission_scope_codes,
)
from team.querysets import (
    get_active_institution_ids,
    get_journal_ids_in_collections,
    get_journal_ids_under_contracts,
)


def scope_related_records(
    user,
    queryset,
    collection_field=None,
    permission=None,
    journal_field=None,
):
    """
    Filtra registros pelo acesso às coleções ou aos periódicos relacionados.
    """
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.is_superuser:
        return queryset

    # Evita alcançar outra coleção do mesmo periódico em registros com ambos os campos.
    scope = get_user_scope_ids(
        user, permission, expand_collections=not (collection_field and journal_field)
    )
    query = Q()
    if collection_field:
        query |= Q(**{f"{collection_field}__in": scope["collection_list_ids"]})
    if journal_field:
        query |= Q(**{f"{journal_field}__in": scope["journal_list_ids"]})

    return queryset.filter(query) if query else queryset.none()


def get_user_scope_ids(
    user, permission=None, *, include_contracts=True, expand_collections=True
):
    """
    Retorna os IDs autorizados, separados em coleções, periódicos e empresas.
    O escopo de periódicos pode incluir os de coleções vinculadas e os
    cobertos por contratos vigentes.
    """
    scopes = get_permission_scope_codes(user, permission)
    collections = set()
    journals = set()
    companies = set()

    if COLLECTION_SCOPE in scopes:
        collections = get_active_institution_ids("team.CollectionMembership", user)

    if JOURNAL_SCOPE in scopes:
        journals = get_active_institution_ids("team.JournalMembership", user)

    if COMPANY_SCOPE in scopes:
        companies = get_active_institution_ids(
            "team.CompanyMembership", user, company__is_active=True
        )

    if expand_collections and collections:
        journals.update(get_journal_ids_in_collections(collections))

    if include_contracts and companies:
        journals.update(get_journal_ids_under_contracts(companies))

    return {
        "collection_list_ids": list(collections),
        "journal_list_ids": list(journals),
        "company_list_ids": list(companies),
    }


def get_team_management_scope_ids(user, model, action):
    """
    Retorna os IDs do escopo para a ação de equipe. Contratos vigentes
    das empresas do usuário não acrescentam periódicos a esse escopo.
    """
    return get_user_scope_ids(
        user, get_model_permission_code(model, action), include_contracts=False
    )
