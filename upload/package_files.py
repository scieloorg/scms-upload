"""
Arquivos gerados a partir do pacote completo (XML, PDFs e imagens)
"""

from upload.utils import file_utils, package_utils


def optimise_package_files(package):
    """
    Cria o pacote otimizado (.optz.zip) e o descompacta ao lado do arquivo do
    pacote, para a pré-visualização
    """
    target = file_utils.generate_filepath_with_new_extension(
        package.file.path, ".optz", True
    )
    with package.full_zip_path() as source:
        package_utils.optimise_package(source, target)
    file_utils.unzip(target)
    return target
