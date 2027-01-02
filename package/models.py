import logging
import mimetypes
import os
import sys
import traceback
from io import BytesIO
from shutil import copyfile
from datetime import datetime
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from django.apps import apps as django_apps
from django.core.files.base import ContentFile
from django.db import IntegrityError, models, transaction
from django.db.models import Q, Count
from django.utils.translation import gettext_lazy as _
from modelcluster.fields import ParentalKey
from modelcluster.models import ClusterableModel
from lxml import etree
from packtools import HTMLGenerator
from packtools.sps.models.v2.article_assets import ArticleAssets
from packtools.sps.pid_provider.xml_sps_lib import (
    XMLWithPre,
    get_xml_with_pre,
)
from packtools.utils import SPPackage
from wagtail.admin.panels import FieldPanel, InlinePanel, ObjectList, TabbedInterface
from wagtail.models import Orderable

from collection.models import Collection, Language
from core.widgets import ReadOnlyPrettyJSONWidget
from core.models import CommonControlField
from core.utils.requester import fetch_data
from core.utils.file_utils import delete_files
from files_storage.models import FileLocation, MinioConfiguration
from files_storage.zip_assets import AssetItem, ZipAssetsMixin
from package import choices
from package import collection_pid_v2_completion as completion
from pid_provider.models import CollectionPidV2, PidProviderXML
from pid_provider.requester import PidRequester


pid_provider_app = PidRequester()


class SPSPkgOptimizeError(Exception):
    ...


class SPSPkgAddPidV3ToZipFileError(Exception):
    ...


class AddPidV3ToXMLFileError(Exception):
    ...

class SPSPkgMultipleObjectReturnedException(Exception):
    ...


def now():
    return datetime.utcnow().isoformat().replace(":", "-").replace(".", "-")


def get_minio_config():
    try:
        return MinioConfiguration.get_files_storage(name="website")
    except Exception as e:
        raise MinioConfiguration.DoesNotExist(e)


def minio_push_file_content(minio, content, mimetype, object_name):
    try:
        return {"uri": minio.fput_content(content, mimetype, object_name)}
    except Exception as e:
        logging.exception(e)
        return {"error_type": str(type(e)), "error_msg": str(e)}


class CheckIsSynchronizedToPidProviderError(Exception):
    ...


class SPSPkgComponentCreateOrUpdateError(Exception):
    ...


class SPSPackageCreateOrUpdateError(Exception):
    ...


class OptimisedSPSPackageError(Exception):
    ...


class XMLVersionXmlWithPreError(Exception):
    ...


class BasicXMLFileSaveError(Exception):
    ...


class PreviewArticlePageFileSaveError(Exception):
    ...


def update_zip_file(zip_xml_file_path, filename, xml_with_pre):
    new_xml = xml_with_pre.tostring(pretty_print=True)
    with TemporaryDirectory() as targetdir:
        new_zip_path = os.path.join(targetdir, os.path.basename(zip_xml_file_path))
        with ZipFile(new_zip_path, "a", compression=ZIP_DEFLATED) as new_zfp:
            with ZipFile(zip_xml_file_path) as zfp:
                for item in zfp.namelist():
                    if item == filename:
                        new_zfp.writestr(item, new_xml)
                    else:
                        new_zfp.writestr(item, zfp.read(item))
        copyfile(new_zip_path, zip_xml_file_path)


def basic_xml_directory_path(instance, filename):
    try:
        return f"{instance.directory_path}/{filename}"
    except AttributeError:
        name, ext = os.path.splitext(filename)
        if "-" in filename:
            subdir = name.replace("-", "/")
            return f"sps_pkg/{subdir}/{filename}"
        else:
            subdir = os.path.join(name[0], name[-1], name)
            return f"xml/{filename}"


class BasicXMLFile(models.Model):
    file = models.FileField(upload_to=basic_xml_directory_path, null=True, blank=True, max_length=300)

    panels = [
        FieldPanel("file"),
    ]

    class Meta:
        abstract = True

    def __str__(self):
        try:
            return f"{self.file.path}"
        except Exception as e:
            return str(e)

    @property
    def xml_with_pre(self):
        try:
            for item in XMLWithPre.create(path=self.file.path):
                return item
        except Exception as e:
            raise XMLVersionXmlWithPreError(
                _("Unable to get xml with pre (XMLVersion) {}: {} {}").format(
                    self.file.path, type(e), e
                )
            )
        
    def save_file(self, name, content, delete_existing=False):
        if delete_existing:
            try:
                delete_files(self.file.path)
            except Exception as e:
                pass
        try:
            self.file.save(name, ContentFile(content))
        except Exception as e:
            raise BasicXMLFileSaveError(f"Unable to save {name}. Exception: {e}")

    def delete(self, using=None, keep_parents=False):
        try:
            delete_files(self.file.path)
        except Exception as e:
            pass
        super().delete(using=using, keep_parents=keep_parents)

    @property
    def text(self):
        with open(self.file.path, "r") as fp:
            return fp.read()

    @property
    def filename(self):
        return f"{now()}.xml"

    @property
    def sps_pkg_name(self):
        try:
            return self.xml_with_pre.sps_pkg_name
        except AttributeError:
            return


def pkg_directory_path(instance, filename):
    sps_pkg_name = instance.sps_pkg_name
    subdir = "/".join(sps_pkg_name.split("-"))
    return f"sps_pkg/{subdir}/{filename}"


def preview_page_directory_path(instance, filename):
    sps_pkg_name = instance.sps_pkg.sps_pkg_name
    subdir = "/".join(sps_pkg_name.split("-"))
    return f"sps_pkg/{subdir}/{filename}"


class SPSPkgComponent(FileLocation, Orderable):
    # herdados de FileLocation
    # - basename = models.TextField(_("Basename"), null=True, blank=True)
    # - uri = models.URLField(_("URI"), null=True, blank=True)
    sps_pkg = ParentalKey("SPSPkg", related_name="components")
    component_type = models.CharField(
        _("Package component type"),
        max_length=32,
        null=True,
        blank=True,
    )
    lang = models.ForeignKey(Language, null=True, blank=True, on_delete=models.SET_NULL)
    xml_elem_id = models.CharField(
        max_length=8,
        null=True,
        blank=True,
    )
    legacy_uri = models.CharField(max_length=250, null=True, blank=True)

    def autocomplete_label(self):
        return f"{self.sps_pkg} {self.basename}"

    class Meta:
        indexes = [
            models.Index(fields=["lang"]),
            models.Index(fields=["component_type"]),
        ]

    panels = FileLocation.panels + [
        FieldPanel("component_type"),
        FieldPanel("lang"),
        FieldPanel("xml_elem_id"),
        FieldPanel("legacy_uri"),
    ]

    @property
    def data(self):
        return dict(
            basename=self.basename,
            uri=self.uri,
            component_type=self.component_type,
            legacy_uri=self.legacy_uri,
            lang=self.lang and self.lang.code2,
            xml_elem_id=self.xml_elem_id,
        )

    @classmethod
    def get(cls, sps_pkg=None, uri=None, basename=None):
        if uri and sps_pkg:
            return cls.objects.get(sps_pkg=sps_pkg, uri=uri)
        if basename and sps_pkg:
            return cls.objects.get(sps_pkg=sps_pkg, basename=basename)
        raise ValueError("SPSPkgComponent.get requires sps_pkg and (uri or basename)")

    @classmethod
    def create_or_update(
        cls,
        user,
        sps_pkg,
        uri=None,
        basename=None,
        component_type=None,
        lang=None,
        legacy_uri=None,
    ):
        try:
            obj = cls.objects.get(sps_pkg=sps_pkg, uri=uri, basename=basename)
            obj.updated_by = user
        except cls.DoesNotExist:
            obj = cls()
            obj.creator = user
            obj.sps_pkg = sps_pkg

        try:
            obj.legacy_uri = legacy_uri or obj.legacy_uri
            obj.uri = uri or obj.uri
            obj.basename = basename or obj.basename
            obj.component_type = component_type or obj.component_type
            if lang:
                obj.lang = Language.get_or_create(creator=user, code2=lang)
            obj.save()
            return obj
        except Exception as e:
            raise SPSPkgComponentCreateOrUpdateError(
                f"Unable to create or update componentfile: {uri} {basename} {e} {str(type(e))}"
            )


class SPSPkg(ZipAssetsMixin, CommonControlField, ClusterableModel):
    """
    Pacote SPS de um artigo em uma coleção

    Artigo presente em mais de uma coleção tem um SPSPkg por coleção,
    com o mesmo pid_v3, pois o XML difere por coleção (pid v2, acrônimo
    do periódico, coleção, data de publicação)

    pid_v3, pid_v2 e ppx não são únicos: o mesmo documento (ppx / pid v3)
    tem um SPSPkg por coleção e o pid v2 pode se repetir entre coleções.

    collection_pid_v2 (documento na coleção) é o vínculo com a coleção.
    Pacotes anteriores à separação por coleção não o têm; são vinculados
    pela migração article 0014_complete_collection_pid_v2 e, o que ficar
    pendente, pela tarefa article.tasks.task_complete_collection_pid_v2
    (ver complete_collection_pid_v2). Quando vinculado,
    ppx, pid_v3 e pid_v2 são mantidos iguais aos de collection_pid_v2.
    """

    pid_v3 = models.CharField(max_length=23, null=True, blank=True)
    pid_v2 = models.CharField(max_length=23, null=True, blank=True)

    ppx = models.ForeignKey(
        PidProviderXML,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )

    # documento na coleção; vazio para pacotes ainda não vinculados
    # (anteriores à separação por coleção), não registrados no pid
    # provider ou sem coleção (ex.: ingresso)
    collection_pid_v2 = models.OneToOneField(
        "pid_provider.CollectionPidV2",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sps_pkg",
    )

    sps_pkg_name = models.CharField(_("SPS Name"), max_length=100, null=True, blank=True)

    # zip só com o XML; PDFs e imagens ficam em asset_items (ver ZipAssetsMixin)
    file = models.FileField(upload_to=pkg_directory_path, null=True, blank=True, max_length=150)

    # XML URI
    xml_uri = models.URLField(null=True, blank=True)

    # pacote veio da migração ou do ingresso de novos conteúdos
    origin = models.CharField(
        max_length=50,
        null=True,
        blank=True,
        choices=choices.PKG_ORIGIN,
    )
    # o pacote pode ter pid_v3, sem estar registrado no pid provider core
    registered_in_core = models.BooleanField(null=True, blank=True)

    valid_components = models.BooleanField(null=True, blank=True)

    texts = models.JSONField(null=True, blank=True)
    valid_texts = models.BooleanField(null=True, blank=True)

    # pacote pode estar presente no Core (pid provider) antes de ser publicado,
    # então é necessário informar para o Core a situação
    is_public = models.BooleanField(null=True, blank=True)

    def __str__(self):
        try:
            return self.file.path
        except Exception as e:
            return self.sps_pkg_name

    panel_files = [
        FieldPanel("xml_uri"),
        FieldPanel("file"),
        InlinePanel("components", label=_("Package component")),
    ]

    panel_status = [
        FieldPanel("collection_pid_v2", read_only=True),
        FieldPanel("origin", read_only=True),
        FieldPanel("is_public", read_only=True),
        FieldPanel("registered_in_core", read_only=True),
        FieldPanel("valid_texts", read_only=True),
        FieldPanel("valid_components", read_only=True),
        FieldPanel("texts", widget=ReadOnlyPrettyJSONWidget()),
    ]

    edit_handler = TabbedInterface(
        [
            ObjectList(panel_status, heading=_("Status")),
            ObjectList(panel_files, heading=_("Files")),
        ]
    )

    class Meta:
        ordering = ["-updated"]

        indexes = [
            models.Index(fields=["pid_v3"]),
            models.Index(fields=["pid_v2"]),
            models.Index(fields=["sps_pkg_name"]),
            models.Index(fields=["valid_texts"]),
            models.Index(fields=["valid_components"]),
            models.Index(fields=["registered_in_core"]),
        ]

    autocomplete_search_field = "sps_pkg_name"

    def autocomplete_label(self):
        return f"{self.sps_pkg_name} {self.pid_v3}"

    # ── documento na coleção (collection_pid_v2) ──

    LINK_FIELDS = ["collection_pid_v2", "ppx", "pid_v3", "pid_v2"]

    @property
    def collection(self):
        return self.collection_pid_v2 and self.collection_pid_v2.collection

    def set_collection_pid_v2(self, collection_pid_v2):
        """
        Vincula o pacote ao documento na coleção e mantém ppx, pid_v3 e
        pid_v2 iguais aos do documento na coleção
        """
        self.collection_pid_v2 = collection_pid_v2
        if not collection_pid_v2:
            return
        self.ppx_id = collection_pid_v2.pid_provider_xml_id
        self.pid_v3 = collection_pid_v2.pid_provider_xml.v3 or self.pid_v3
        self.pid_v2 = collection_pid_v2.pid_v2 or self.pid_v2

    def get_ppx_id(self):
        """
        PidProviderXML do pacote: o do documento na coleção ou, na falta
        dele, ppx ou o único do pid_v3 (legado)
        """
        if self.collection_pid_v2_id:
            return self.collection_pid_v2.pid_provider_xml_id
        return completion.get_unique_ppx_id(django_apps, self.ppx_id, self.pid_v3)

    def get_pid_v2(self):
        """
        PID v2 do pacote: o do documento na coleção ou, na falta dele,
        pid_v2 (legado)
        """
        if self.collection_pid_v2_id and self.collection_pid_v2.pid_v2:
            return self.collection_pid_v2.pid_v2
        return self.pid_v2

    def get_article_proc_of_unique_collection(self):
        """
        ArticleProc do pacote se todos os ArticleProc que o referenciam (ou,
        na falta, os do seu pid v2) são da mesma coleção; senão, None
        (não arrisca vincular o pacote à coleção errada)
        """
        return completion.get_article_proc_of_unique_collection(django_apps, self)

    def complete_collection_pid_v2(self, user=None, sync_fields=False):
        """
        Vincula ao documento na coleção (collection_pid_v2) o pacote
        anterior à separação por coleção, somente se não houver ambiguidade
        (ver package.collection_pid_v2_completion.link_sps_pkg)

        sync_fields: se False, ppx, pid_v3 e pid_v2 (legado) são mantidos e
        somente os vazios são completados

        Retorna o resultado: "linked", "already_linked", "no_ppx",
        "no_collection" ou "taken" (documento na coleção já tem outro
        pacote)
        """
        return completion.link_sps_pkg(
            django_apps, self, user and user.id, sync_fields
        )

    @classmethod
    def complete_collection_pid_v2_batch(cls, user, last_id=0, batch_size=100):
        """
        Vincula ao documento na coleção um lote de pacotes ainda não
        vinculados, com id > last_id, em ordem de id
        (ver package.collection_pid_v2_completion.complete_batch)

        Retorna (stats, last_id, done)
        """
        return completion.complete_batch(
            django_apps, "SPSPkg", user and user.id, last_id, batch_size
        )

    @staticmethod
    def get_collection_pid_v2(user, ppx_id, collection, pid_v2=None, journal_acron=None):
        """
        Registro do documento (ppx) na coleção, ao qual o pacote é vinculado
        """
        if not ppx_id or not collection:
            return None
        return CollectionPidV2.get_or_create(
            user, ppx_id, collection, pid_v2=pid_v2, journal_acron=journal_acron
        )

    def fix_sps_pkg_name(self, save=False):
        try:
            sps_pkg_name = self.xml_with_pre.sps_pkg_name
        except Exception as e:
            return False
        if self.sps_pkg_name != sps_pkg_name:
            self.sps_pkg_name = sps_pkg_name
            if save:
                self.save()
            return True
        return False

    @classmethod
    def fix_sps_pkg_names(cls, pid_v3, pid_v2, pkg_name_list, batch_size=200):
        to_update = []
        for item in cls.objects.filter(
            Q(sps_pkg_name__in=pkg_name_list) |
            Q(pid_v2=pid_v2, sps_pkg_name__isnull=True) |
            Q(pid_v3=pid_v3, sps_pkg_name__isnull=True)
        ):
            if item.fix_sps_pkg_name():  # calcula mas não salva
                to_update.append(item)
        if to_update:
            cls.objects.bulk_update(to_update, ["sps_pkg_name"], batch_size=batch_size)
        return len(to_update)

    @property
    def xml_with_pre(self):
        for item in XMLWithPre.create(path=self.file.path):
            return item

    @property
    def is_migrated(self):
        return self.origin == choices.PKG_ORIGIN_MIGRATION

    @property
    def main_lang(self):
        try:
            return self.texts["xml_langs"][0]
        except (TypeError, KeyError, IndexError):
            return None

    @property
    def pdfs(self):
        main_lang = None
        for item in self.components.filter(component_type="rendition"):
            if item.lang:
                lang = item.lang.code2
            else:
                # PDF do idioma principal pode não ter idioma registrado
                main_lang = main_lang or self.main_lang
                lang = main_lang
            yield {
                "lang": lang,
                "url": item.uri,
                "basename": item.basename,
                "legacy_uri": item.legacy_uri,
            }

    @property
    def htmls(self):
        for item in self.components.filter(component_type="html"):
            yield {"lang": item.lang and item.lang.code2, "url": item.uri}

    @property
    def supplementary_materials(self):
        for item in self.components.filter(component_type="supplementary-material"):
            yield {
                "lang": item.lang and item.lang.code2,
                "url": item.uri,
                "basename": item.basename,
                "legacy_uri": item.legacy_uri,
                "xml_elem_id": item.xml_elem_id,
            }

    @classmethod
    def delete_related_items(cls, qs):
        SPSPkgComponent.objects.filter(sps_pkg__in=qs).delete()
        return qs.delete()

    def set_registered_in_core(self, value):
        PidRequester.set_registered_in_core(self.pid_v3, value)

    @classmethod
    def search_by_ppx_id(cls, ppx_id, collection=None):
        # o mesmo ppx (pid_v3) tem um SPSPkg por coleção
        qs = cls.objects.filter(ppx_id=ppx_id)
        if collection:
            qs = qs.filter(collection_pid_v2__collection=collection)
        obj = qs.order_by("-updated").first()
        if not obj:
            raise cls.DoesNotExist
        return obj

    @classmethod
    def search_by_identifiers(
        cls,
        sps_pkg_name=None,
        pkg_name_list=None,
        queryset=None,
    ):
        qs = Q()
        params = {}
        if sps_pkg_name:
            params["sps_pkg_name"] = sps_pkg_name
            qs |= Q(sps_pkg_name=sps_pkg_name)
        if pkg_name_list:
            params["sps_pkg_name__in"] = pkg_name_list
            qs |= Q(sps_pkg_name__in=pkg_name_list)

        if not params:
            raise ValueError(
                "SPSPkg.get requires at least one of sps_pkg_name, pkg_name_list"
            )

        if queryset is None:
            queryset = cls.objects

        items = queryset.filter(qs)
        found = list(items)
        if not found:
            raise cls.DoesNotExist
        if len(found) == 1:
            return found[0]

        ids_found_by_any_identifier = set(
            items.values_list("id", flat=True)
        )
        ids_found_by_all_identifiers = set(
            queryset.filter(**params).values_list("id", flat=True)
        )

        if ids_found_by_any_identifier == ids_found_by_all_identifiers:
            return items.order_by("-updated").first()

        data = [item.data for item in items]
        raise SPSPkgMultipleObjectReturnedException(data)

    @classmethod
    def get(cls, collection_pid_v2, user=None):
        """
        Obtém o pacote do documento na coleção (chave determinística)

        Na falta do pacote vinculado, procura o pacote do mesmo documento
        (ppx / pid v3) ainda não vinculado (anterior à separação por
        coleção), completa o vínculo e o retorna se for desta coleção.

        Para busca pelo nome do pacote, que serve à identificação humana,
        usar get_unlinked_by_sps_pkg_name.
        """
        if not collection_pid_v2:
            raise cls.DoesNotExist("SPSPkg.get requires collection_pid_v2")
        try:
            return cls.objects.get(collection_pid_v2=collection_pid_v2)
        except cls.DoesNotExist:
            pass
        ppx = collection_pid_v2.pid_provider_xml
        q = Q(ppx_id=ppx.id)
        if ppx.v3:
            q |= Q(ppx__isnull=True, pid_v3=ppx.v3)
        obj = cls._link_unlinked(
            user, collection_pid_v2, cls.objects.filter(q, collection_pid_v2__isnull=True)
        )
        if not obj:
            raise cls.DoesNotExist
        return obj

    @classmethod
    def _link_unlinked(cls, user, collection_pid_v2, queryset):
        """
        Completa o vínculo dos pacotes não vinculados (queryset) e retorna o
        primeiro que pertence ao documento na coleção (collection_pid_v2)
        """
        for item in queryset.order_by("-updated"):
            result = item.complete_collection_pid_v2(user)
            if item.collection_pid_v2_id == collection_pid_v2.id:
                return item
            if result == "no_ppx":
                # pacote sem registro no pid provider, mas da mesma coleção
                article_proc = item.get_article_proc_of_unique_collection()
                if (
                    article_proc
                    and article_proc.collection_id == collection_pid_v2.collection_id
                ):
                    return item
        return None

    @classmethod
    def get_unlinked_by_sps_pkg_name(cls, sps_pkg_name):
        """
        Obtém, pelo nome, o pacote ainda não vinculado a um documento na
        coleção (sem collection_pid_v2), ex.: pacotes legados
        """
        if not sps_pkg_name:
            raise cls.DoesNotExist(
                "SPSPkg.get_unlinked_by_sps_pkg_name requires sps_pkg_name"
            )
        return cls.search_by_identifiers(
            sps_pkg_name=sps_pkg_name,
            queryset=cls.objects.filter(collection_pid_v2__isnull=True),
        )

    @staticmethod
    def is_reusable(sps_pkg, collection_pid_v2):
        """
        Indica se o SPSPkg atual do processo (ex.: ArticleProc.sps_pkg) pode
        ser reaproveitado para o documento na coleção: pacotes sem
        collection_pid_v2 (ex.: migrados antes da separação por coleção)
        podem estar compartilhados pelos ArticleProc de mais de uma coleção;
        neste caso, não é reaproveitado, senão passaria a ser o pacote desta
        coleção também para as outras
        """
        if not (sps_pkg and sps_pkg.pk and collection_pid_v2):
            return False
        if sps_pkg.collection_pid_v2_id is not None:
            return sps_pkg.collection_pid_v2_id == collection_pid_v2.id
        return not sps_pkg.articleproc_set.exclude(
            collection=collection_pid_v2.collection
        ).exists()

    @classmethod
    def _get_to_update(
        cls, user, sps_pkg_name, collection_pid_v2, current_sps_pkg, ppx_id
    ):
        """
        Obtém o pacote a atualizar ou None (criar)
        """
        if collection_pid_v2:
            # pacote do documento na coleção, vinculado ou vinculável
            try:
                return cls.get(collection_pid_v2, user)
            except cls.DoesNotExist:
                pass
            # pacote legado com o mesmo nome, se for desta coleção
            if sps_pkg_name:
                obj = cls._link_unlinked(
                    user,
                    collection_pid_v2,
                    cls.objects.filter(
                        sps_pkg_name=sps_pkg_name, collection_pid_v2__isnull=True
                    ),
                )
                if obj:
                    return obj
            if cls.is_reusable(current_sps_pkg, collection_pid_v2):
                return current_sps_pkg
            return None

        # sem coleção (ex.: ingresso): pacote não vinculado do documento
        if ppx_id:
            obj = (
                cls.objects.filter(ppx_id=ppx_id, collection_pid_v2__isnull=True)
                .order_by("-updated")
                .first()
            )
            if obj:
                return obj
        try:
            return cls.get_unlinked_by_sps_pkg_name(sps_pkg_name)
        except cls.DoesNotExist:
            return None

    @classmethod
    def _create_or_update(
        cls,
        user,
        sps_pkg_name,
        registered_in_core,
        pkg_name_list,
        collection_pid_v2=None,
        current_sps_pkg=None,
        ppx_id=None,
        pid_v3=None,
        pid_v2=None,
    ):
        obj = cls._get_to_update(
            user, sps_pkg_name, collection_pid_v2, current_sps_pkg, ppx_id
        )
        if not obj:
            obj = cls()
            obj.creator = user

        # update
        obj.ppx_id = ppx_id or obj.ppx_id
        obj.pid_v3 = pid_v3 or obj.pid_v3
        obj.pid_v2 = pid_v2 or obj.pid_v2
        if collection_pid_v2:
            obj.set_collection_pid_v2(collection_pid_v2)
        obj.sps_pkg_name = sps_pkg_name
        obj.registered_in_core = registered_in_core
        obj.updated_by = user
        obj.save()

        # mantém o nome (identificação humana) igual ao do pacote
        if (
            obj.collection_pid_v2
            and sps_pkg_name
            and obj.collection_pid_v2.sps_pkg_name != sps_pkg_name
        ):
            obj.collection_pid_v2.sps_pkg_name = sps_pkg_name
            obj.collection_pid_v2.save(update_fields=["sps_pkg_name"])
        return obj

    @classmethod
    def create_or_update(
        cls,
        user,
        sps_pkg_zip_path,
        origin,
        is_public,
        original_pkg_components,
        texts,
        article_proc,
    ):
        try:
            operation = article_proc.start(user, "SPSPkg.create_or_update")
            obj = cls.add_pid_v3_to_zip(user, sps_pkg_zip_path, is_public, article_proc)
            if not obj:
                operation.finish(user, completed=False, detail=sps_pkg_zip_path)
                return

            obj.origin = origin or obj.origin
            obj.is_public = is_public or obj.is_public
            obj.texts = texts
            obj.save()

            obj.save_pkg_zip_file(user, sps_pkg_zip_path, article_proc)

            if origin == choices.PKG_ORIGIN_UPLOAD:
                # QA revisions must not overwrite objects referenced by Production.
                obj._subdir = None
                obj._subdir = f"{obj.subdir}/submissions/{article_proc.pk}"
            obj.upload_package_to_the_cloud(user, original_pkg_components, article_proc)
            obj.validate(True)

            operation.finish(user, completed=obj.is_complete, detail=obj.data)

            return obj

        except Exception as e:
            logging.exception(e)
            exc_type, exc_value, exc_traceback = sys.exc_info()
            operation.finish(
                user,
                exc_traceback=exc_traceback,
                exception=e,
            )

    def validate(self, save=False):
        texts = self.texts
        if not texts:
            self.valid_texts = False
        elif texts.get("html_langs"):
            self.valid_texts = (
                set(texts.get("xml_langs"))
                == set(texts.get("html_langs"))
            )
        else:
            self.valid_texts = set(texts.get("xml_langs")) == set(
                texts.get("pdf_langs")
            )
        if save:
            self.save()

    @property
    def is_complete(self):
        return self.registered_in_core and self.valid_texts and self.valid_components

    @property
    def data(self):
        return dict(
            collection=self.collection and self.collection.acron,
            sps_pkg_name=self.sps_pkg_name,
            pid_v3=self.pid_v3,
            pid_v2=self.get_pid_v2(),
            ppx_id=self.ppx_id,
            is_complete=self.is_complete,
            registered_in_core=self.registered_in_core,
            valid_texts=self.valid_texts,
            valid_components=self.valid_components,
            texts=self.texts,
            components=[item.data for item in self.components.all()],
        )

    # OBSOLETO: o pid v2 é corrigido por coleção em proc.models.ArticleProc.fix_pid_v2
    def fix_pid_v2(self, user, correct_pid_v2):
        return pid_provider_app.fix_pid_v2(user, self.pid_v3, correct_pid_v2)

    @classmethod
    def add_pid_v3_to_zip(cls, user, zip_xml_file_path, is_public, article_proc):
        """
        Solicita PID versão 3

        """
        with TemporaryDirectory() as targetdir:
            with ZipFile(zip_xml_file_path) as zipf_source:
                for item in zipf_source.namelist():
                    if not item.endswith(".xml"):
                        continue
                    xml_zip_path = os.path.join(targetdir, os.path.basename(zip_xml_file_path))
                    with ZipFile(xml_zip_path, "w", compression=ZIP_DEFLATED) as zipf_destination:
                        zipf_destination.writestr(item, zipf_source.read(item))
                    return cls._add_pid_v3_to_zip(user, zip_xml_file_path, is_public, article_proc, xml_zip_path)

    @classmethod
    def _add_pid_v3_to_zip(cls, user, zip_xml_file_path, is_public, article_proc, xml_zip_path):
        """
        Solicita PID versão 3

        """
        try:
            response = None
            operation = None
            for response in pid_provider_app.request_pid_for_xml_zip(
                xml_zip_path,
                user,
                is_published=is_public,
                article_proc=article_proc,
            ):  
                operation = article_proc.start(user, "request_pid_for_xml_zip")

                if response.get("error_type"):
                    raise Exception(_("Unable to register pid"))

                xml_with_pre = response.pop("xml_with_pre")

                pkg_name_list = xml_with_pre.pkg_name_variations
                cls.fix_sps_pkg_names(response["v3"], response["v2"], pkg_name_list)

                # ArticleProc é por coleção; Package (upload) não tem coleção
                collection_pid_v2 = cls.get_collection_pid_v2(
                    user,
                    response.get("ppx_id"),
                    getattr(article_proc, "collection", None),
                    pid_v2=response["v2"],
                    journal_acron=xml_with_pre.journal_acron,
                )
                obj = cls._create_or_update(
                    user=user,
                    sps_pkg_name=xml_with_pre.sps_pkg_name,
                    registered_in_core=response.get("registered_in_core"),
                    pkg_name_list=pkg_name_list,
                    collection_pid_v2=collection_pid_v2,
                    current_sps_pkg=getattr(article_proc, "sps_pkg", None),
                    ppx_id=response.get("ppx_id"),
                    pid_v3=response["v3"],
                    pid_v2=response["v2"],
                )

                if response.get("changed"):
                    update_zip_file(zip_xml_file_path, response["filename"], xml_with_pre)

                operation.finish(
                    user,
                    completed=obj.registered_in_core,
                    detail=response,
                )
                return obj
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            if operation:
                response["traceback"] = traceback.format_exc()
                operation.finish(
                    user,
                    exception=e,
                    detail=response,
                )
            raise SPSPkgAddPidV3ToZipFileError(
                f"Unable to add pid v3 to {zip_xml_file_path}, got {response}. Exception {type(e)} {e}"
            )

    def save_pkg_zip_file(self, user, zip_file_path, article_proc):
        operation = article_proc.start(user, "save_pkg_zip_file")
        filename = self.sps_pkg_name + ".zip"
        # saved original
        try:
            with open(zip_file_path, "rb") as fp:
                self.save_file(filename, fp.read())
            operation.finish(
                user,
                completed=True,
                detail={"source": zip_file_path, "saved": filename},
            )
        except Exception as e:
            exc_type, exc_value, exc_traceback = sys.exc_info()
            operation.finish(
                user,
                exc_traceback=exc_traceback,
                exception=e,
                detail={"source": zip_file_path, "saved": False},
            )

    def save_file(self, name, content):
        try:
            self.save_zip(name, content)
        except Exception as e:
            raise Exception(f"Unable to save {name}. Exception: {e}")

    @property
    def subdir(self):
        """
        Rota do pacote no MinIO

        Padrão: <issn>/<acron>/<vol>/<num>/<artigo>
        Documento em mais de uma coleção (ppx.collections, que recebe no
        registro todas as coleções do periódico), quando o pacote está
        vinculado a uma coleção: <col_acron>/<issn>/<acron>/...
        evitando que o mesmo sps_pkg_name em coleções diferentes grave nos
        mesmos objetos. Sem coleção vinculada, mantém a rota sem coleção.

        Objetos já gravados não são movidos: as URIs registradas
        (SPSPkgComponent.uri, xml_uri) continuam válidas e a rota nova só
        vale para novas cargas.
        """
        if not hasattr(self, "_subdir") or not self._subdir:
            sps_pkg_name = self.sps_pkg_name
            subdir = sps_pkg_name[:9]
            suffix = sps_pkg_name[10:]
            subdir = os.path.join(subdir, "/".join(suffix.split("-")))
            collection_subdir = self.get_collection_subdir()
            if collection_subdir:
                subdir = os.path.join(collection_subdir, subdir)
            self._subdir = subdir
        return self._subdir

    def get_collection_subdir(self):
        """
        Pasta da coleção na rota do pacote no MinIO: acrônimo da coleção
        do pacote, se o documento está em mais de uma coleção; senão, None
        """
        collection = self.collection
        if (
            collection
            and collection.acron
            and self.ppx_id
            and self.ppx.collections.count() > 1
        ):
            return collection.acron
        return None

    def upload_package_to_the_cloud(self, user, original_pkg_components, article_proc):
        self.save()
        self.components.all().delete()

        minio = get_minio_config()
        xml_with_pre = self.upload_items_to_the_cloud(
            user,
            minio,
            article_proc,
            "upload_zip_content_to_the_cloud",
            self.upload_zip_content_to_the_cloud,
            **{"original_pkg_components": original_pkg_components},
        )
        self.upload_items_to_the_cloud(
            user,
            minio,
            article_proc,
            "upload_xml_to_the_cloud",
            self.upload_xml_to_the_cloud,
            **{"xml_with_pre": xml_with_pre},
        )
        self.upload_items_to_the_cloud(
            user,
            minio,
            article_proc,
            "upload_article_page_to_the_cloud",
            self.upload_article_page_to_the_cloud,
        )
        self.valid_components = not self.components.filter(uri__isnull=True).exists()
        self.save()

    def upload_items_to_the_cloud(
        self, user, minio, article_proc, operation_title, callable_get_items, **params
    ):
        op = article_proc.start(user, operation_title)
        response = callable_get_items(user, minio, **params)
        detail = dict(response)
        try:
            xml_with_pre = detail.pop("xml_with_pre")
        except KeyError:
            xml_with_pre = None

        completed = True
        for item in response["items"]:
            try:
                k = item["uri"]
            except KeyError:
                completed = False
                break
        op.finish(user, completed=completed, detail=detail)
        return xml_with_pre

    def upload_to_the_cloud(
        self,
        user,
        minio,
        filename,
        ext,
        content,
        component_type,
        lang=None,
        legacy_uri=None,
        error=None,
        error_type=None,
    ):
        try:
            uri = None
            response = {}

            if content:
                mimetype = mimetypes.types_map.get(ext.lower()) or "application/octet-stream"
                response = minio_push_file_content(
                    minio,
                    content=content,
                    mimetype=mimetype,
                    object_name=f"{self.subdir}/{filename}",
                )
                uri = response["uri"]
        except Exception as e:
            error = str(e)
            error_type = str(type(e))

        if error:
            response.update(
                dict(
                    basename=filename,
                    error=error,
                    error_type=error_type,
                )
            )
        SPSPkgComponent.create_or_update(
            user=user,
            sps_pkg=self,
            uri=uri,
            basename=filename,
            component_type=component_type,
            lang=lang,
            legacy_uri=legacy_uri,
        )
        response["filename"] = filename
        return response

    def upload_zip_content_to_the_cloud(self, user, minio, original_pkg_components):
        with self.full_zip_path() as source_path:
            return self._upload_zip_content_to_the_cloud(
                user, minio, original_pkg_components, source_path
            )

    def _upload_zip_content_to_the_cloud(
        self, user, minio, original_pkg_components, source_path
    ):
        result = {}
        try:
            with TemporaryDirectory() as targetdir:
                with TemporaryDirectory() as workdir:
                    filename = self.sps_pkg_name + ".zip"
                    zip_file_path = os.path.join(targetdir, filename)
                    package = SPPackage.from_file(source_path, workdir)
                    package.optimise(new_package_file_path=zip_file_path, preserve_files=False)
                    result = self.upload_components_to_the_cloud(user, minio, original_pkg_components, zip_file_path)
                    detail = {"source": self.file.path, "zip_file_path": zip_file_path, "optimized": True}
        except Exception as e:
            zip_file_path = source_path
            detail = {
                "source": zip_file_path,
                "zip_file_path": zip_file_path,
                "optimized": False,
                "message": str(e),
                "error": str(type(e)),
            }
            result = self.upload_components_to_the_cloud(user, minio, original_pkg_components, zip_file_path)
        result.update(detail)
        return result

    def upload_components_to_the_cloud(self, user, minio, original_pkg_components, zip_file_path):
        xml_with_pre = None
        items = []
        with ZipFile(zip_file_path) as optimised_fp:
            for item in set(optimised_fp.namelist()):
                name, ext = os.path.splitext(item)
                content = optimised_fp.read(item)
                if ext == ".xml":
                    xml_with_pre = get_xml_with_pre(content.decode("utf-8"))

                else:
                    component = original_pkg_components.get(item) or {}
                    if not ext:
                        legacy_uri = component.get("legacy_uri")
                        if legacy_uri:
                            _, ext = os.path.splitext(legacy_uri)
                            if ext:
                                item = item + ext
                    result = self.upload_to_the_cloud(
                        user=user,
                        minio=minio,
                        filename=item,
                        ext=ext,
                        content=content,
                        component_type=component.get("component_type") or "asset",
                        lang=component.get("lang"),
                        legacy_uri=component.get("legacy_uri"),
                    )
                    items.append(result)
        return {"xml_with_pre": xml_with_pre, "items": items}

    def upload_xml_to_the_cloud(self, user, minio, xml_with_pre):
        replacements = {}
        for item in self.components.filter(uri__isnull=False).iterator():
            replacements[item.basename] = item.uri
            name_without_ext, file_ext = os.path.splitext(item.basename)
            if file_ext:
                replacements[name_without_ext] = item.uri
        if replacements:
            xml_assets = ArticleAssets(xml_with_pre.xmltree)
            xml_assets.replace_names(replacements)

        content = xml_with_pre.tostring(pretty_print=True).encode("utf-8")

        filename = self.sps_pkg_name + ".xml"

        result = self.upload_to_the_cloud(
            user, minio, filename, ".xml", content, "xml", lang=None, legacy_uri=None
        )
        self.xml_uri = result.get("uri")
        self.save()
        return {"items": [result]}

    def generate_article_html_pages(self):
        try:
            generator = HTMLGenerator.parse(
                etree.parse(BytesIO(fetch_data(self.xml_uri))),
                valid_only=False,
                xslt="3.0",
            )
            for lang in generator.languages:
                suffix = f"-{lang}"
                yield {
                    "filename": f"{self.sps_pkg_name}{suffix}.html",
                    "content": str(generator.generate(lang)),
                    "lang": lang,
                    "ext": ".html",
                    "component_type": "html",
                }
        except Exception as exc:
            for lang in self.texts["xml_langs"]:
                suffix = f"-{lang}"
                yield {
                    "uri": self.xml_uri,
                    "filename": f"{self.sps_pkg_name}{suffix}.html",
                    "error": str(exc),
                    "error_type": str(type(exc)),
                    "lang": lang,
                    "ext": ".html",
                    "component_type": "html",
                }

    def upload_article_page_to_the_cloud(self, user, minio):
        items = []
        for item in self.generate_article_html_pages():
            lang = item["lang"]
            try:
                content = item["content"].encode("utf-8")
            except KeyError:
                content = None
            if not content:
                continue
            response = self.upload_to_the_cloud(
                user,
                minio,
                item["filename"],
                item["ext"],
                content,
                item["component_type"],
                lang,
                legacy_uri=None,
                error=item.get("error"),
                error_type=item.get("error_type"),
            )
            items.append(response)
        return {"items": items}

    def synchronize(self, user, article_proc):
        pass
        # zip_xml_file_path = self.file.path

        # logging.info(f"Synchronize {zip_xml_file_path}")
        # for response in pid_provider_app.request_pid_for_xml_zip(
        #     zip_xml_file_path, user, is_published=self.is_public
        # ):
        #     if not response["synchronized"]:
        #         continue

        #     if response.get("v3") and self.pid_v3 != response.get("v3"):
        #         # atualiza conteúdo de zip
        #         with ZipFile(zip_xml_file_path, "a", compression=ZIP_DEFLATED) as zf:
        #             zf.writestr(
        #                 response["filename"],
        #                 response["xml_with_pre"].tostring(pretty_print=True),
        #             )

        #         self.upload_xml_to_the_cloud(user, response["xml_with_pre"], article_proc)
        #         self.upload_article_page_to_the_cloud(user, article_proc)

        #     self.registered_in_core = response["synchronized"]
        #     self.save()

    @property
    def pub_date(self):
        # esta data deveria ser completa (AAAA-MM-DD)
        xml_with_pre = self.xml_with_pre
        if not xml_with_pre:
            return None
        pub_date = xml_with_pre.article_publication_date
        if not pub_date:
            return None
        if len(pub_date) == 10:
            return pub_date
        # em caso de data incompleta, tenta retornar a data completa, completando com 06 o mes ausente e com 15 o dia ausente
        return xml_with_pre.get_complete_publication_date()

    def add_ppx(self, user, save=False):
        """
        Completa ppx (e pid_v3 / pid_v2), consultando o pid provider, e,
        se save, salva e vincula o pacote ao documento na coleção
        (collection_pid_v2), se a coleção não for ambígua
        """
        for registered in pid_provider_app.is_registered_xml_zip(self.file.path):
            try:
                self.ppx_id = registered["ppx_id"]
            except KeyError:
                return registered
            self.pid_v3 = registered.get("v3") or self.pid_v3
            self.pid_v2 = registered.get("v2") or self.pid_v2
            self.updated_by = user
            if not save:
                return None
            self.save()
            result = self.complete_collection_pid_v2(user, sync_fields=True)
            if not self.collection_pid_v2_id:
                return {
                    **registered,
                    "error_msg": f"Unable to link the package to the document in the collection: {result}",
                }

    @classmethod
    def complete_ppx(cls, user, sps_pkg_id_list=None, pkg_name_substr=None, pid_v2_subst=None):
        """
        Vincula ao documento na coleção (collection_pid_v2) os pacotes
        selecionados ainda não vinculados. Somente os pacotes sem ppx
        consultam o pid provider.
        """
        if not sps_pkg_id_list and not pkg_name_substr and not pid_v2_subst:
            raise ValueError("SPSPkg.complete_ppx requires sps_pkg_id_list or pkg_name_substr or pid_v2_subst")
        filters = {
            "collection_pid_v2__isnull": True,
        }
        qs = Q()
        if sps_pkg_id_list:
            qs |= Q(id__in=sps_pkg_id_list)
        if pkg_name_substr:
            qs |= Q(sps_pkg_name__contains=pkg_name_substr)
        if pid_v2_subst:
            qs |= Q(pid_v2__contains=pid_v2_subst) | Q(articleproc__pid__contains=pid_v2_subst)

        failures = []
        success = []
        for sps_pkg in cls.objects.filter(qs, **filters).distinct().iterator():
            name = sps_pkg.sps_pkg_name
            try:
                if sps_pkg.ppx_id:
                    result = sps_pkg.complete_collection_pid_v2(user)
                    response = {"error_msg": f"Unable to link the package to the document in the collection: {result}"}
                else:
                    response = sps_pkg.add_ppx(user, save=True)
                if sps_pkg.collection_pid_v2_id:
                    success.append(name)
                    continue
                response = response or {}
                response["name"] = name
                failures.append(response)
            except Exception:
                failures.append({
                    "name": name,
                    "response": traceback.format_exc(),
                })
        return {
            "failures": failures,
            "success": success,
        }

    @classmethod
    def select_by_pid_v2_prefix(cls, prefix):
        """
        Pacotes cujo pid v2 (do pacote ou do ArticleProc) começa com prefix
        """
        ids = cls.objects.filter(
            Q(pid_v2__startswith=prefix)
            | Q(articleproc__pid__startswith=prefix)
        ).values("id")
        return cls.objects.filter(id__in=ids)

    @classmethod
    def exclude_invalid_records(
        cls,
        user,
        issue_proc_pid,
        delete_sps_pkg_which_ppx_is_missing,
        delete_sps_pkg_which_is_duplicated,
    ):
        try:
            return cls._exclude_invalid_records(
                user,
                issue_proc_pid,
                delete_sps_pkg_which_ppx_is_missing,
                delete_sps_pkg_which_is_duplicated,
            )
        except Exception as e:
            return {"error": str(e), "error_type": str(type(e)), "traceback": traceback.format_exc()}

    @classmethod
    def _exclude_invalid_records(
        cls,
        user,
        issue_pid,
        delete_sps_pkg_which_ppx_is_missing,
        delete_sps_pkg_which_is_duplicated,
    ):
        total_deletado = 0
        response = {}
        exceptions = []
        prefix_article_pid = f"S{issue_pid}"
        sps_pkgs = cls.select_by_pid_v2_prefix(prefix_article_pid)
        response["total_sps_pkgs"]= sps_pkgs.count()
        response["params"] = {
            "delete_sps_pkg_which_ppx_is_missing": delete_sps_pkg_which_ppx_is_missing,
            "delete_sps_pkg_which_is_duplicated": delete_sps_pkg_which_is_duplicated,
        }

        # vincula ao documento na coleção os pacotes ainda não vinculados,
        # para que os duplicados sejam avaliados por coleção
        link_stats = {}
        for sps_pkg in sps_pkgs.filter(
            ppx__isnull=False, collection_pid_v2__isnull=True
        ):
            result = sps_pkg.complete_collection_pid_v2(user)
            link_stats[result] = link_stats.get(result, 0) + 1
        response["complete_collection_pid_v2"] = link_stats

        if delete_sps_pkg_which_ppx_is_missing:
            # 1. Remoção por falta de ppx
            to_delete = sps_pkgs.filter(ppx__isnull=True)
            if to_delete:
                try:
                    qtd_deleted, _ignored = cls.delete_related_items(to_delete)
                    response["total_delete_sps_pkg_which_ppx_is_missing"] = qtd_deleted
                    total_deletado += qtd_deleted
                    # consulta novamente
                    sps_pkgs = cls.select_by_pid_v2_prefix(prefix_article_pid)
                except Exception as e:
                    exceptions.append({
                        "action": "deleting due to missing ppx",
                        "exception": traceback.format_exc()
                    })
        if delete_sps_pkg_which_is_duplicated:
            # 2. Remoção por duplicidade
            duplicated_items = []
            # o mesmo ppx tem um SPSPkg por coleção: duplicado é o que repete
            # o par (ppx, coleção); pacotes que continuam sem vínculo ao
            # documento na coleção (coleção ambígua) não são avaliados, pois
            # podem ser de coleções diferentes
            ppx_field = "ppx_id"
            collection_field = "collection_pid_v2__collection_id"
            multiple_values = (
                sps_pkgs.filter(ppx__isnull=False, collection_pid_v2__isnull=False)
                .values(ppx_field, collection_field)
                .annotate(total=Count("id"))
                .filter(total__gt=1)
                .values_list(ppx_field, collection_field)
            )
            total_delete_sps_pkg_which_is_duplicated = 0
            for value in list(multiple_values or []):
                try:
                    # Filtra os registros que possuem este valor específico duplicado
                    ppx_id, collection_id = value
                    sps_pkgs_which_same_ppx = sps_pkgs.filter(
                        ppx_id=ppx_id, collection_pid_v2__collection_id=collection_id
                    )
                    sps_pkgs_which_same_ppx = sps_pkgs_which_same_ppx.order_by("-updated")
                    data = {"value": value, "total": sps_pkgs_which_same_ppx.count()}

                    keep = sps_pkgs_which_same_ppx.first()

                    # Executa a deleção e soma ao totalizador
                    qtd_deletada, _ignored = cls.delete_related_items(
                        sps_pkgs_which_same_ppx.exclude(id=keep.id)
                    )
                    data["total_deleted"] = qtd_deletada
                    duplicated_items.append(data)
                    total_delete_sps_pkg_which_is_duplicated += qtd_deletada
                except Exception as e:
                    exceptions.append({
                        "action": "removing duplicity",
                        "item": value,
                        "exception": traceback.format_exc()
                    })
            response["total_delete_sps_pkg_which_is_duplicated"] = total_delete_sps_pkg_which_is_duplicated
            response["exceptions"] = exceptions
            response["duplicated_items"] = duplicated_items
            total_deletado += total_delete_sps_pkg_which_is_duplicated
        response["total_deleted_items"] = total_deletado
        return response


class SPSPkgAssetItem(AssetItem):
    """PDF, imagem ou outro arquivo do pacote (ver ZipAssetsMixin)"""

    sps_pkg = models.ForeignKey(
        SPSPkg, on_delete=models.CASCADE, related_name="asset_items"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["sps_pkg", "name"], name="unique_sps_pkg_asset_item"
            )
        ]
