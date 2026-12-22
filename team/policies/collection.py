from team.permissions import (
    COLLECTION_SCOPE,
    can_view_model_choices,
    get_model_permission_code,
    get_permission_scope_codes,
    has_global_team_management_permission,
)
from team.policies.scopes import (
    get_user_scope_ids,
    scope_related_records,
)
from team.querysets import get_active_institution_ids, get_collection_ids_for_journals


def scope_collection_records(
    user,
    queryset,
    collection_field=None,
    permission=None,
    journal_field=None,
):
    """
    Filtra os registros do app de coleção para a permissão informada.

    A consulta de coleções pode incluir as dos periódicos acessíveis.
    A gestão global de equipes permite consultar e editar configurações
    de sites de todas as coleções.
    """
    if not user or not user.is_authenticated:
        return queryset.none()

    if user.is_superuser:
        return queryset

    if permission == "collection.view_collection":
        return queryset.filter(
            pk__in=get_collection_ids_for_permission(user, permission)
        )

    if (
        permission
        and permission.startswith("collection.")
        and has_global_site_configuration_scope(user, queryset.model)
    ):
        return queryset

    return scope_related_records(
        user,
        queryset,
        collection_field=collection_field,
        permission=permission,
        journal_field=journal_field,
    )


def get_selectable_collections(user, queryset):
    """
    Retorna as coleções selecionáveis em filtros e buscas de leitura.
    """
    if not can_view_model_choices(user, queryset.model):
        return queryset.none()

    if has_global_team_management_permission(user):
        return queryset

    permission = get_model_permission_code(queryset.model, "view")

    return scope_collection_records(user, queryset, permission=permission)


def get_editable_collections(user, queryset, model, action):
    """
    Retorna as coleções acessíveis para a ação e indica se o acesso foi
    limitado aos vínculos ativos do usuário.
    """
    if (
        not user
        or user.is_superuser
        or has_global_site_configuration_scope(user, model)
    ):
        return queryset, False

    permission = get_model_permission_code(model, action)
    if COLLECTION_SCOPE not in get_permission_scope_codes(user, permission):
        return queryset.none(), False

    ids = get_active_institution_ids("team.CollectionMembership", user)

    return queryset.filter(pk__in=ids), True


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
