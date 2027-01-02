"""
Download do pacote publicado do documento (XML com pid v3, PDFs e imagens),
usado como ponto de partida para errata, retratação etc.
"""

import os
import shutil
from tempfile import TemporaryFile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from django.db.models import Q


def get_published_packages(article, articles):
    """
    Pacotes do documento, um por coleção

    Parameters
    ----------
    article : Article
    articles : QuerySet
        artigos que o usuário pode acessar
    """
    same_document = Q(pk=article.pk)
    if article.pp_xml_id:
        same_document |= Q(pp_xml_id=article.pp_xml_id)
    items = (
        articles.filter(same_document, sps_pkg__isnull=False)
        .select_related("sps_pkg__collection_pid_v2__collection")
        .order_by("pk")
    )
    return [item.sps_pkg for item in items]


def has_file(sps_pkg):
    return bool(sps_pkg.file) and sps_pkg.file.storage.exists(sps_pkg.file.name)


def _get_folder(sps_pkg, used):
    """
    Pasta do pacote no zip: acrônimo da coleção; sem coleção ou se repetido,
    acrescenta o id do pacote
    """
    acron = sps_pkg.collection and sps_pkg.collection.acron
    folder = acron if acron and acron not in used else f"{acron or 'pkg'}-{sps_pkg.pk}"
    used.add(folder)
    return folder


def _copy_items(source, target, folder):
    """Copia em partes, sem carregar PDFs e imagens inteiros em memória"""
    for item in source.infolist():
        if item.is_dir():
            continue
        info = ZipInfo(
            f"{folder}/{os.path.basename(item.filename)}", date_time=item.date_time
        )
        info.compress_type = ZIP_DEFLATED
        info.file_size = item.file_size
        with source.open(item) as src, target.open(info, "w") as dst:
            shutil.copyfileobj(src, dst)


def create_zip_file(packages):
    """
    Cria um único zip, com uma pasta por coleção

    Retorna o arquivo temporário, apagado ao ser fechado
    """
    fp = TemporaryFile()
    try:
        used = set()
        with ZipFile(fp, "w") as target:
            for sps_pkg in packages:
                with sps_pkg.file.open("rb") as content, ZipFile(content) as source:
                    _copy_items(source, target, _get_folder(sps_pkg, used))
    except Exception:
        fp.close()
        raise
    fp.seek(0)
    return fp
