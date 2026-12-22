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


def get_current_contracts(*, today=None):
    """
    Retorna os contratos ativos de empresas ativas, vigentes na data
    informada ou na data local de hoje.
    """
    contract_model = apps.get_model("team", "JournalCompanyContract")
    today = today or timezone.localdate()

    return contract_model.objects.filter(
        is_active=True, company__is_active=True
    ).filter(
        Q(start_date__isnull=True) | Q(start_date__lte=today),
        Q(end_date__isnull=True) | Q(end_date__gte=today),
    )


def get_current_contracts_for_company_member(company_ids, user_id, journal_id):
    """
    Retorna os contratos vigentes no periódico para as empresas informadas
    em que o usuário ativo tem vínculo ativo.
    """
    return get_current_contracts().filter(
        company_id__in=company_ids,
        company__memberships__user_id=user_id,
        company__memberships__is_active=True,
        company__memberships__user__is_active=True,
        journal_id=journal_id,
    )


def get_journal_ids_under_contracts(company_ids):
    """
    Retorna os IDs dos periódicos com contrato vigente para as empresas
    informadas.
    """
    return (
        get_current_contracts()
        .filter(company_id__in=company_ids)
        .values_list("journal_id", flat=True)
    )


def get_company_ids_under_contracts(journal_ids):
    """
    Retorna os IDs das empresas com contrato vigente nos periódicos informados.
    """
    return (
        get_current_contracts()
        .filter(journal_id__in=journal_ids)
        .values_list("company_id", flat=True)
    )
