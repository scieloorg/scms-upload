from team.permissions import has_global_team_management_permission
from team.policies.scopes import get_user_scope_ids
from team.querysets import get_collection_ids_for_journals


def get_collection_ids_for_permission(user, permission):
    """
    Retorna os IDs das coleções em que o usuário pode exercer a permissão.
    Em ações de leitura, inclui as coleções dos periódicos aos quais tem acesso.
    """
    scope = get_user_scope_ids(user, permission, expand_collections=False)
    ids = set(scope["collection_list_ids"])

    if permission.startswith(("collection.view_", "journal.view_", "upload.view_")):
        ids.update(get_collection_ids_for_journals(scope["journal_list_ids"]))

    return ids


def has_global_site_configuration_scope(user, model):
    """
    Indica se o usuário tem escopo para acessar configurações de sites em
    todas as coleções da instância.
    """
    return (
        model._meta.label_lower == "collection.websiteconfiguration"
        and has_global_team_management_permission(user)
    )
