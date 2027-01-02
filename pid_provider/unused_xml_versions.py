"""
Remoção de XMLVersion que nenhum registro usa: versões anteriores do XML, que
ficam no disco depois que a coleção passa a usar uma versão mais nova
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone

from pid_provider.models import XMLVersion

# XMLVersion é criada antes de ser indicada como a versão atual da coleção;
# as recentes podem ser de um registro em andamento
MIN_DAYS = 7


def select_unused_xml_versions(min_days=MIN_DAYS):
    """
    Consulta todas as relações que apontam para XMLVersion, inclusive as que
    forem criadas no futuro
    """
    items = XMLVersion.objects.filter(
        created__lt=timezone.now() - timedelta(days=min_days)
    )
    for relation in XMLVersion._meta.get_fields(include_hidden=True):
        if not (relation.auto_created and not relation.concrete):
            continue
        items = items.exclude(
            Exists(
                relation.related_model._base_manager.filter(
                    **{relation.field.name: OuterRef("pk")}
                )
            )
        )
    return items


def delete_xml_version(pk, min_days=MIN_DAYS):
    """
    Apaga o registro e o arquivo. Retorna o total de bytes ou None, se passou
    a ser usado depois da seleção.

    O registro é apagado antes do arquivo: uma versão em uso nunca fica sem
    o arquivo.
    """
    with transaction.atomic():
        # trava o registro antes de conferir o uso: nenhum outro processo
        # passa a usá-lo entre a conferência e a remoção
        XMLVersion.objects.select_for_update().filter(pk=pk).first()
        item = select_unused_xml_versions(min_days).filter(pk=pk).first()
        if not item:
            return None
        name, storage = item.file.name, item.file.storage
        item.delete()
    size = 0
    try:
        if name and not XMLVersion.objects.filter(file=name).exists():
            size = storage.size(name)
            storage.delete(name)
    except FileNotFoundError:
        pass
    except OSError as e:
        logging.exception(e)
    return size


def delete_unused_xml_versions(min_days=MIN_DAYS, delete=False):
    """
    Apaga as versões sem uso (ou só as conta, se not delete). Pode ser
    interrompido e executado novamente.
    """
    items = select_unused_xml_versions(min_days)
    if not delete:
        return {"total": items.count(), "size": None}
    total = size = 0
    for pk in items.order_by("pk").values_list("pk", flat=True).iterator():
        deleted_size = delete_xml_version(pk, min_days)
        if deleted_size is None:
            continue
        total += 1
        size += deleted_size
    return {"total": total, "size": size}
