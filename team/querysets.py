from django.apps import apps
from django.db.models import Q
from django.utils import timezone


def get_active_memberships(membership_model_label, **filters):
    """
    Retorna os vínculos ativos que correspondem aos filtros informados.
    """
    membership_model = apps.get_model(membership_model_label)

    return membership_model.objects.filter(is_active=True, **filters)


def get_active_institution_ids(membership_model_label, user, **filters):
    """
    Retorna o conjunto de IDs das instituições em que o usuário tem
    vínculo ativo.
    """
    memberships = get_active_memberships(membership_model_label, user=user, **filters)

    return set(memberships.values_list(memberships.model.institution_field, flat=True))


def get_active_collection_memberships_for_journal(journal):
    """
    Retorna os vínculos ativos das coleções em que o periódico está cadastrado.
    """
    return get_active_memberships(
        "team.CollectionMembership", collection__journalcollection__journal=journal
    )


def get_journal_ids_in_collections(collection_ids):
    """
    Retorna os IDs dos periódicos pertencentes às coleções informadas.
    """
    journal_collection_model = apps.get_model("journal", "JournalCollection")

    return journal_collection_model.objects.filter(
        collection_id__in=collection_ids, journal__isnull=False
    ).values_list("journal_id", flat=True)


def get_collection_ids_for_journals(journal_ids):
    """
    Retorna os IDs das coleções às quais os periódicos informados pertencem.
    """
    journal_collection_model = apps.get_model("journal", "JournalCollection")

    return journal_collection_model.objects.filter(
        journal_id__in=journal_ids
    ).values_list("collection_id", flat=True)
