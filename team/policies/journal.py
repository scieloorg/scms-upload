from team.permissions import (
    can_view_model_choices,
    get_model_permission_code,
    has_global_team_management_permission,
)
from team.policies.scopes import (
    get_user_scope_ids,
    scope_related_records,
)


def get_journal_ids_for_permission(user, permission):
    """
    Retorna os IDs dos periódicos em que o usuário pode exercer a permissão
    (por coleção, equipe do periódico ou contrato vigente de empresa).
    """
    scope = get_user_scope_ids(user, permission)

    return set(scope["journal_list_ids"])


def has_active_collection_or_journal_scope(user):
    """
    Indica se há escopo ativo de coleção ou periódico para o usuário.
    Superusuários ativos têm acesso global.
    """
    if not user or not user.is_active:
        return False

    if user.is_superuser:
        return True

    scope = get_user_scope_ids(user)

    return bool(scope["collection_list_ids"] or scope["journal_list_ids"])


def get_selectable_journals(user, queryset):
    """
    Retorna os periódicos selecionáveis em filtros e buscas de leitura.
    """
    if not can_view_model_choices(user, queryset.model):
        return queryset.none()

    if has_global_team_management_permission(user):
        return queryset

    permission = get_model_permission_code(queryset.model, "view")

    return scope_related_records(
        user, queryset, permission=permission, journal_field="pk"
    )
