"""
Verificações da publicação do pacote nos sites (QA e público) de cada
coleção.
"""

from upload import choices
from upload.flow_checks.validation_check import (
    is_editorial_pending,
    requires_exceptional_publication_approval,
)
from upload.publication_results import (
    PUBLICATION_BLOCKED,
    PUBLICATION_FAILED,
    PUBLICATION_UNCONFIRMED,
)

QA = "QA"

PUBLIC = "PUBLIC"


def get_collection_websites(collection_websites, collection_acron, websites):
    """
    Sites em que o pacote é publicado na coleção: os decididos para ela
    (collection_websites, se informado) ou, sem decisão por coleção (ex.:
    chamada que não informa as coleções), os sites solicitados (websites)
    """
    if collection_websites is None:
        return list(websites or [])
    return list(collection_websites.get(collection_acron) or [])


def get_publication_operation_name(website_kind, collection=None):
    """
    Nome do evento de publicação do pacote no site (na coleção): é a
    evidência de que o artigo foi publicado no site da coleção
    """
    name = f"Package.publish on {website_kind}"
    if collection:
        name += f" ({collection.acron})"
    return name


def keeps_public_approval_after_qa(package):
    """
    A publicação no QA não desfaz a aprovação para o site público dos
    pacotes que dependem de decisão conjunta
    """
    return (
        package.qa_decision == choices.PACKAGE_STATUS_READY_TO_PUBLISH
        and package.status
        in (choices.PACKAGE_STATUS_READY_TO_PUBLISH, choices.PACKAGE_STATUS_PUBLISHED)
        and bool(package.change_role or package.linked.exists())
    )


def should_mark_as_preview_after_qa(package):
    return not (
        is_editorial_pending(package.status) or keeps_public_approval_after_qa(package)
    )


def updates_article_status_on_qa(package):
    """O original de uma solicitação de mudança não altera o status do artigo"""
    return package.change_role != choices.CPR_ORIGINAL


def is_publication_completed(response):
    return bool((response or {}).get("result") == "OK")


def retry_requires_exceptional_approval(package):
    """Restringe o reenvio em produção quando a exceção é obrigatória ou foi concedida."""
    return (
        requires_exceptional_publication_approval(package)
        or package.get_current_exceptional_publication_approval() is not None
    )


def get_publication_retry(package, *, situations=None):
    """
    Retorna o destino e a situação de uma tentativa que pode ser refeita.
    A retentativa em produção exige uma aprovação vigente quando houver
    erros críticos ou bloqueantes. Em QA, um bloqueante permite apenas
    concluir localmente um ciclo já confirmado por todas as coleções.
    """
    if package.status not in choices.PUBLICATION_RETRY_STATUSES:
        return None

    purpose = (
        PUBLIC if package.status == choices.PACKAGE_STATUS_READY_TO_PUBLISH else QA
    )

    if (
        purpose == PUBLIC
        and requires_exceptional_publication_approval(package)
        and not package.get_collections_with_current_exceptional_approval()
    ):
        return None

    if (
        purpose == QA
        and package.blocking_errors
        and package.get_pending_publication_collections(QA) != set()
    ):
        return None

    situation = (
        package.publication_situation(purpose) if situations is None else situations[purpose]
    )

    if situation["state"] in (
        PUBLICATION_FAILED,
        PUBLICATION_BLOCKED,
        PUBLICATION_UNCONFIRMED,
    ):
        return purpose, situation

    return None
