"""
Arquivo de ``ArticleProc.processed_xml``, necessário somente até o registro do
pacote SPS: depois, o XML atualizado (com pid v3) está em ``XMLVersion``.

O pacote não pode ser gerado a partir de ``XMLVersion``: nela, os nomes dos
ativos digitais já são os do pacote SPS, e não os originais, usados para
localizar os arquivos migrados. Para gerar o pacote novamente, o XML é obtido
de novo do arquivo migrado (``ArticleProc.get_xml``).
"""

import logging

from tracker import choices as tracker_choices


def has_processed_xml_file(article_proc):
    field = article_proc.processed_xml
    return bool(field) and field.storage.exists(field.name)


def has_registered_xml(article_proc):
    """Indica se o XML da coleção está registrado, com o arquivo existente"""
    sps_pkg = article_proc.sps_pkg
    collection_pid_v2 = sps_pkg and sps_pkg.collection_pid_v2
    version = collection_pid_v2 and collection_pid_v2.current_version
    return bool(
        version and version.file and version.file.storage.exists(version.file.name)
    )


def can_delete_processed_xml_file(article_proc):
    return bool(
        article_proc.processed_xml
        and article_proc.sps_pkg_status == tracker_choices.PROGRESS_STATUS_DONE
        and has_registered_xml(article_proc)
    )


def delete_processed_xml_file(article_proc):
    """
    Apaga o arquivo, se o XML já está registrado. Retorna o total de bytes.

    O arquivo é apagado antes de atualizar o registro: se for interrompido
    entre um e outro, basta executar novamente.
    """
    if not can_delete_processed_xml_file(article_proc):
        return 0

    model = type(article_proc)
    field = article_proc.processed_xml
    name, storage = field.name, field.storage
    size = 0
    try:
        # arquivo de outro ArticleProc é mantido
        shared = (
            model.objects.filter(processed_xml=name)
            .exclude(pk=article_proc.pk)
            .exists()
        )
        if not shared and storage.exists(name):
            size = storage.size(name)
            storage.delete(name)
    except OSError as e:
        logging.exception(e)
        return 0
    article_proc.processed_xml = None
    model.objects.filter(pk=article_proc.pk).update(processed_xml=None)
    return size


def select_items_to_delete(model):
    return (
        model.objects.filter(
            sps_pkg_status=tracker_choices.PROGRESS_STATUS_DONE,
            sps_pkg__collection_pid_v2__current_version__isnull=False,
        )
        .exclude(processed_xml="")
        .exclude(processed_xml__isnull=True)
        .select_related("sps_pkg__collection_pid_v2__current_version")
    )
