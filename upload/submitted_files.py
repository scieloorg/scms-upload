"""
Arquivo enviado pelo produtor (PackageZip.file), dispensável depois que o seu
conteúdo está nos documentos (Package) criados a partir dele
"""

import hashlib
import logging
import os
from functools import partial
from zipfile import BadZipFile, ZipFile

from django.db import transaction


def _is_ignored(info):
    """O que a separação do zip em documentos também ignora (ver PkgZip)"""
    return info.is_dir() or os.path.basename(info.filename).startswith(".")


def has_all_content_in_packages(pkg_zip):
    """
    Indica se cada arquivo do zip está em algum documento: o XML pelo nome,
    pois muda depois do envio (ex.: recebe o PID v3), e os demais pelo
    conteúdo. Documentos ainda não convertidos (com o zip completo) não contam.
    """
    xml_names = set()
    hashes = set()
    for package in pkg_zip.packages.all():
        with ZipFile(package.file.path) as zf:
            xml_names.update(zf.namelist())
        hashes.update(
            package.asset_items.values_list("asset_file__sha256", flat=True)
        )
    with ZipFile(pkg_zip.file.path) as zf:
        for info in zf.infolist():
            if _is_ignored(info):
                continue
            name = os.path.basename(info.filename)
            if name.lower().endswith(".xml"):
                if name not in xml_names:
                    return False
                continue
            with zf.open(info) as fp:
                if hashlib.file_digest(fp, "sha256").hexdigest() not in hashes:
                    return False
    return True


def delete_submitted_file(pkg_zip):
    """
    Apaga o arquivo enviado, se todo o conteúdo está nos documentos, e mantém o
    registro. Retorna o total de bytes ou None, se foi mantido.
    """
    if not pkg_zip.file:
        return None
    try:
        if not has_all_content_in_packages(pkg_zip):
            return None
        size = pkg_zip.file.size
    except (OSError, ValueError, BadZipFile) as e:
        # arquivo ausente ou inválido: fica como está, para ser analisado
        logging.exception(e)
        return None
    name, storage = pkg_zip.file.name, pkg_zip.file.storage
    with transaction.atomic():
        pkg_zip.file = ""
        pkg_zip.save(update_fields=["file"])
        transaction.on_commit(partial(storage.delete, name))
    return size
