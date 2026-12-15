from team.permissions import (
    COLLECTION_SCOPE,
    COMPANY_SCOPE,
    JOURNAL_SCOPE,
    get_permission_scope_codes,
)
from team.querysets import (
    get_active_institution_ids,
    get_journal_ids_in_collections,
    get_journal_ids_under_contracts,
)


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
