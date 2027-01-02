"""
Pacote otimizado (XML e imagens para web), gerado a partir do pacote completo e
usado na validação e na pré-visualização
"""

import os
import shutil
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from django.db import transaction

from files_storage.zip_assets import replace_asset_items
from upload.models import Package
from upload.utils import file_utils, package_utils


def optimise_package_files(package):
    """
    Cria o pacote otimizado (.optz.zip) e grava os seus arquivos para a
    pré-visualização. Quem chama apaga o zip depois de usá-lo.
    """
    target = file_utils.generate_filepath_with_new_extension(
        package.file.path, file_utils.OPTIMISED_SUFFIX, True
    )
    with package.full_zip_path() as source:
        package_utils.optimise_package(source, target)
    save_preview_files(package, target)
    return target


def save_preview_files(package, zip_path):
    with transaction.atomic(), ZipFile(zip_path) as source:
        replace_asset_items(
            package.preview_items,
            source,
            [info for info in source.infolist() if not info.is_dir()],
        )


def render_package_html(package, xml_path, language):
    files = {
        item.name: item.asset_file.file
        for item in package.preview_items.select_related("asset_file")
    }
    if xml_path not in files:
        # pacote anterior (com a pasta .optz) ou que não foi otimizado
        return package_utils.render_html(package.file.name, xml_path, language)
    with files[xml_path].open("rb") as fp:
        content = fp.read()
    return package_utils.generate_preview_html(
        content, language, urls={name: file.url for name, file in files.items()}
    )


def find_preview_folders(root):
    """Pastas .optz, da pré-visualização de versões anteriores do sistema"""
    for dirpath, dirnames, _filenames in os.walk(root):
        for name in dirnames:
            if name.endswith(file_utils.OPTIMISED_SUFFIX):
                yield os.path.join(dirpath, name)
        dirnames[:] = [
            name for name in dirnames if not name.endswith(file_utils.OPTIMISED_SUFFIX)
        ]


def move_preview_folder(folder, root):
    """
    Passa os arquivos da pasta para package.preview_items e apaga a pasta. A
    pasta que não é de nenhum pacote é só apagada. Retorna se era de um pacote.
    """
    name = os.path.relpath(folder, root)[: -len(file_utils.OPTIMISED_SUFFIX)]
    package = Package.objects.filter(file=f"{name}.zip").first()
    if package and not package.preview_items.exists():
        with TemporaryDirectory() as dirname:
            save_preview_files(
                package,
                shutil.make_archive(os.path.join(dirname, "preview"), "zip", folder),
            )
    shutil.rmtree(folder)
    file_utils.delete_file(f"{folder}.zip")
    return bool(package)
