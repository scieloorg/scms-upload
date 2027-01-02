"""
Pacotes otimizados (``.optz.zip``) gravados ao lado do pacote por versões
anteriores do sistema, que repetem o conteúdo da pasta ``.optz``, usada na
pré-visualização
"""

import os

from upload.utils.file_utils import OPTIMISED_SUFFIX


def find_optimised_zip_files(root):
    """
    Obtém (caminho, tamanho) dos ``.optz.zip`` que têm a pasta ``.optz``
    correspondente. Sem a pasta, o arquivo é mantido.
    """
    suffix = f"{OPTIMISED_SUFFIX}.zip"
    for dirpath, dirnames, filenames in os.walk(root):
        folders = set(dirnames)
        for filename in filenames:
            if not filename.endswith(suffix):
                continue
            if filename[: -len(".zip")] not in folders:
                continue
            path = os.path.join(dirpath, filename)
            yield path, os.path.getsize(path)
        # o conteúdo das pastas descompactadas não interessa
        dirnames[:] = [d for d in dirnames if not d.endswith(OPTIMISED_SUFFIX)]


def delete_optimised_zip_files(root, delete=False):
    """
    Apaga os ``.optz.zip`` (ou só os conta, se not delete). Pode ser
    interrompido e executado novamente.
    """
    total = size = 0
    for path, file_size in find_optimised_zip_files(root):
        if delete:
            os.unlink(path)
        total += 1
        size += file_size
    return {"total": total, "size": size}
