from team.policies.collection import scope_collection_records
from team.policies.scopes import scope_related_records


def scope_by_membership(
    user,
    queryset,
    collection_field=None,
    permission=None,
    journal_field=None,
):
    """
    Encaminha a consulta à policy de coleção ou ao escopo relacionado comum.
    """
    policy = scope_related_records
    if queryset.model._meta.app_label == "collection":
        policy = scope_collection_records

    return policy(
        user,
        queryset,
        collection_field=collection_field,
        permission=permission,
        journal_field=journal_field,
    )
