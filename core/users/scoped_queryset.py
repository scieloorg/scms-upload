from django.apps import apps
from django.contrib.auth import get_user_model

from team.policies.collection import (
    get_selectable_collections,
    scope_collection_records,
)
from team.policies.company import get_selectable_companies
from team.policies.journal import get_selectable_journals
from team.policies.membership import get_membership_user_choices
from team.policies.scopes import scope_related_records

RELATED_CHOICE_POLICIES = {
    "collection.collection": get_selectable_collections,
    "journal.journal": get_selectable_journals,
    "team.company": get_selectable_companies,
}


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


def get_scoped_choices_queryset(user, queryset):
    """
    Encaminha as opções de um campo à policy do modelo, quando registrada.
    """
    policy = RELATED_CHOICE_POLICIES.get(queryset.model._meta.label_lower)
    if policy is None:
        return queryset

    return policy(user, queryset)


def get_autocomplete_queryset(user, model_label):
    """
    Encaminha o autocomplete à policy do modelo, ou retorna None para usar
    o comportamento padrão da integração.
    """
    label = model_label.lower()
    if label in RELATED_CHOICE_POLICIES:
        model = apps.get_model(label)
        return get_scoped_choices_queryset(user, model.objects.all())

    user_model = get_user_model()
    if label == user_model._meta.label_lower:
        return get_membership_user_choices(user, user_model.objects.all())

    return None
