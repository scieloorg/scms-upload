"""
Pacote zip que guarda os PDFs e as imagens uma única vez

O arquivo zip do registro fica somente com o XML, a parte que muda. Os demais
arquivos ficam em AssetFile, um por conteúdo, e são ligados ao registro por
itens (nome no pacote + AssetFile). O zip completo é remontado quando
necessário. Registros sem itens têm o zip completo no arquivo.
"""

import hashlib
import os
import shutil
from contextlib import contextmanager
from functools import partial
from io import BytesIO
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from django.core.files.base import ContentFile, File
from django.db import models, transaction
from django.utils.translation import gettext_lazy as _

from files_storage.models import AssetFile


class AssetItem(models.Model):
    """
    Arquivo de um pacote. O nome fica no item porque o mesmo conteúdo pode
    ter nomes diferentes em cada pacote.
    """

    wagtail_reference_index_ignore = True

    name = models.CharField(_("Name"), max_length=255)
    asset_file = models.ForeignKey(AssetFile, on_delete=models.PROTECT)

    class Meta:
        abstract = True

    def __str__(self):
        return self.name


def _is_asset(info):
    return not info.is_dir() and os.path.splitext(info.filename)[1].lower() != ".xml"


def _create_zip_without_assets(source):
    content = BytesIO()
    with ZipFile(content, "w", compression=ZIP_DEFLATED) as target:
        for info in source.infolist():
            if not _is_asset(info) and not info.is_dir():
                target.writestr(info.filename, source.read(info))
    return content.getvalue()


def _get_sha256(source, info):
    with source.open(info) as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def replace_asset_items(items, source=None, infos=()):
    """
    Troca os itens de um registro pelos arquivos de um zip

    items: itens do registro (ex.: package.asset_items)
    source: ZipFile
    infos: ZipInfo dos arquivos do zip que serão itens

    Requer transação. Os AssetFile que ficaram sem uso são apagados no final
    dela.
    """
    previous_ids = list(items.values_list("asset_file_id", flat=True))
    items.all().delete()
    # em ordem de conteúdo, para que processos simultâneos travem os registros
    # na mesma sequência
    hashes = sorted((_get_sha256(source, info), info.filename) for info in infos)
    for sha256, name in hashes:
        with source.open(name) as fp:
            asset_file = AssetFile.get_or_create(
                sha256, os.path.splitext(name)[1], File(fp)
            )
        items.create(name=name, asset_file=asset_file)
    if previous_ids:
        transaction.on_commit(partial(AssetFile.delete_unused, previous_ids))


class ZipAssetsMixin(models.Model):
    """
    Requer o campo ``file`` e itens (subclasse de AssetItem) com
    related_name="asset_items"
    """

    class Meta:
        abstract = True

    def save_zip(self, filename, content):
        """
        Grava o zip (bytes) separando os PDFs e as imagens. O conteúdo que não
        é um zip é gravado como está, para que a validação aponte o problema.

        O arquivo anterior e os AssetFile que ficaram sem uso só são apagados
        depois que os novos estão gravados.
        """
        storage = self.file.storage
        previous_name = self.file.name
        with transaction.atomic():
            try:
                with ZipFile(BytesIO(content)) as source:
                    self.file.save(
                        filename, ContentFile(_create_zip_without_assets(source))
                    )
                    replace_asset_items(
                        self.asset_items,
                        source,
                        [info for info in source.infolist() if _is_asset(info)],
                    )
            except BadZipFile:
                self.file.save(filename, ContentFile(content))
                replace_asset_items(self.asset_items)
            if previous_name and previous_name != self.file.name:
                transaction.on_commit(partial(storage.delete, previous_name))

    def get_zip_names(self):
        """Nomes de todos os arquivos do pacote"""
        with ZipFile(self.file.path) as source:
            names = source.namelist()
        names.extend(self.asset_items.order_by("name").values_list("name", flat=True))
        return names

    def write_full_zip(self, path):
        """Grava em path o zip completo"""
        shutil.copyfile(self.file.path, path)
        items = self.asset_items.select_related("asset_file").order_by("name")
        if not items:
            return
        with ZipFile(path, "a", compression=ZIP_DEFLATED) as target:
            for item in items:
                with item.asset_file.file.open("rb") as src:
                    with target.open(item.name, "w", force_zip64=True) as dst:
                        shutil.copyfileobj(src, dst)

    @contextmanager
    def full_zip_path(self):
        """
        Caminho do zip completo, somente para leitura: o do próprio registro,
        se não tem itens, ou uma cópia temporária, apagada no final
        """
        if not self.asset_items.exists():
            yield self.file.path
            return
        with TemporaryDirectory() as dirname:
            path = os.path.join(dirname, os.path.basename(self.file.name))
            self.write_full_zip(path)
            yield path

    def separate_assets(self):
        """
        Separa os PDFs e as imagens do registro que ainda tem o zip completo.
        Retorna se foi separado.
        """
        if not self.file or self.asset_items.exists():
            return False
        try:
            with ZipFile(self.file.path) as source:
                if not any(_is_asset(info) for info in source.infolist()):
                    return False
        except BadZipFile:
            return False
        with self.file.open("rb") as fp:
            content = fp.read()
        with transaction.atomic():
            # o zip anterior só é apagado no final da transação
            self.save_zip(os.path.basename(self.file.name), content)
            self._check_asset_items()
        return True

    def _check_asset_items(self):
        for item in self.asset_items.select_related("asset_file"):
            with item.asset_file.file.open("rb") as fp:
                sha256 = hashlib.file_digest(fp, "sha256").hexdigest()
            if sha256 != item.asset_file.sha256:
                raise ValueError(f"Unexpected content in {item.asset_file}")
