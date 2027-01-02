import os
import io
import zipfile
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch, PropertyMock
from datetime import datetime

from django.test import SimpleTestCase, TestCase
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test.utils import isolate_apps, override_settings

from package.models import (
    now,
    get_minio_config,
    minio_push_file_content,
    update_zip_file,
    basic_xml_directory_path,
    pkg_directory_path,
    preview_page_directory_path,
    BasicXMLFile,
    SPSPkgComponent,
    SPSPkg,
    BasicXMLFileSaveError,
    XMLVersionXmlWithPreError,
    SPSPkgComponentCreateOrUpdateError,
    SPSPkgMultipleObjectReturnedException,
    MinioConfiguration,
)
from collection.models import Collection, Language
from pid_provider.models import CollectionPidV2, PidProviderXML

User = get_user_model()


def make_collection_pid_v2(user, acron="scl", ppx=None, pid_v2=None, v3=None):
    """Documento (PidProviderXML) na coleção (CollectionPidV2)"""
    collection = Collection.objects.get_or_create(
        acron=acron, defaults={"creator": user}
    )[0]
    ppx = ppx or PidProviderXML.objects.create(creator=user, v3=v3)
    return CollectionPidV2.objects.create(
        creator=user, pid_provider_xml=ppx, collection=collection, pid_v2=pid_v2
    )


def make_sps_pkg(collection_pid_v2=None, **kwargs):
    """
    SPSPkg vinculado ao documento na coleção, com ppx, pid_v3 e pid_v2
    iguais aos dele
    """
    sps_pkg = SPSPkg(**kwargs)
    sps_pkg.set_collection_pid_v2(collection_pid_v2)
    sps_pkg.save()
    return sps_pkg


def make_article_proc(user, collection, sps_pkg=None, pid=None):
    from proc.models import ArticleProc

    return ArticleProc.objects.create(
        creator=user, collection=collection, sps_pkg=sps_pkg, pid=pid
    )


class UtilityFunctionsTestCase(TestCase):
    def test_now_format(self):
        result = now()
        self.assertIsInstance(result, str)
        self.assertNotIn(":", result)
        self.assertNotIn(".", result)

    @patch("files_storage.models.MinioConfiguration.get_files_storage")
    def test_get_minio_config_success(self, mock_get_files_storage):
        mock_instance = MagicMock()
        mock_get_files_storage.return_value = mock_instance
        
        result = get_minio_config()
        mock_get_files_storage.assert_called_once_with(name="website")
        self.assertEqual(result, mock_instance)

    @patch("files_storage.models.MinioConfiguration.get_files_storage")
    def test_get_minio_config_failure(self, mock_get_files_storage):
        mock_get_files_storage.side_effect = Exception("Connection error")
        with self.assertRaises(MinioConfiguration.DoesNotExist):
            get_minio_config()

    def test_minio_push_file_content_failure(self):
        mock_minio = MagicMock()
        mock_minio.fput_content.side_effect = Exception("Upload failure")
        
        res = minio_push_file_content(mock_minio, b"content", "text/xml", "file.xml")
        
        self.assertIn("error_type", res)
        self.assertEqual(res["error_msg"], "Upload failure")

    def test_update_zip_file(self):
        zip_buffer = io.BytesIO()
        with zipfile.ZipFile(zip_buffer, "w") as zf:
            zf.writestr("test.xml", "<old/>")
            zf.writestr("other.txt", "keep me")

        temp_zip = self.id() + "_test.zip"
        with open(temp_zip, "wb") as f:
            f.write(zip_buffer.getvalue())

        try:
            mock_xml_pre = MagicMock()
            mock_xml_pre.tostring.return_value = b"<new_xml/>"

            update_zip_file(temp_zip, "test.xml", mock_xml_pre)

            with zipfile.ZipFile(temp_zip, "r") as zf:
                self.assertEqual(zf.read("test.xml"), b"<new_xml/>")
                self.assertEqual(zf.read("other.txt"), b"keep me")
        finally:
            if os.path.exists(temp_zip):
                os.remove(temp_zip)

    def test_directory_paths(self):
        class DummyInstance:
            directory_path = "custom/path"
            sps_pkg_name = "sps-pkg-v1"

        class DummyChildInstance:
            sps_pkg = DummyInstance()

        self.assertEqual(basic_xml_directory_path(DummyInstance(), "file.xml"), "custom/path/file.xml")
        self.assertEqual(basic_xml_directory_path(object(), "abc-def.xml"), "sps_pkg/abc/def/abc-def.xml")
        self.assertEqual(basic_xml_directory_path(object(), "simple.xml"), "xml/simple.xml")
        self.assertEqual(pkg_directory_path(DummyInstance(), "file.zip"), "sps_pkg/sps/pkg/v1/file.zip")
        self.assertEqual(preview_page_directory_path(DummyChildInstance(), "preview.html"), "sps_pkg/sps/pkg/v1/preview.html")


@isolate_apps("package")
class BasicXMLFileTestCase(SimpleTestCase):
    def setUp(self):
        class DummyBasicXMLFile(BasicXMLFile):
            class Meta:
                app_label = "package"

        self.xml_obj = DummyBasicXMLFile()
        self.xml_obj.file = MagicMock()
        self.xml_obj.file.path = "/tmp/test_file.xml"

    def test_str_representation(self):
        self.assertEqual(str(self.xml_obj), "/tmp/test_file.xml")

    @patch("package.models.XMLWithPre.create")
    def test_xml_with_pre_property_success(self, mock_create):
        mock_create.return_value = ["parsed_xml"]
        self.assertEqual(self.xml_obj.xml_with_pre, "parsed_xml")

    @patch("package.models.XMLWithPre.create")
    def test_xml_with_pre_property_error(self, mock_create):
        mock_create.side_effect = Exception("Parse error")
        with self.assertRaises(XMLVersionXmlWithPreError):
            _ = self.xml_obj.xml_with_pre

    @patch("package.models.delete_files")
    def test_save_and_delete_file(self, mock_delete):
        self.xml_obj.file.save = MagicMock()
        self.xml_obj.save_file("updated.xml", b"<updated/>", delete_existing=True)
        mock_delete.assert_called_with("/tmp/test_file.xml")
        self.xml_obj.file.save.assert_called_once()


class SPSPkgSaveFileTestCase(TestCase):
    """
    O mesmo artigo em mais de uma coleção tem um SPSPkg por coleção, com o
    mesmo nome de pacote e na mesma pasta: o storage acrescenta um sufixo ao
    nome do segundo zip
    """

    NAME = "0034-8910-rsp-38-02-24"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)

        user = User.objects.create_user(username="testuser", password="password")
        self.pkg_scl = SPSPkg.objects.create(creator=user, sps_pkg_name=self.NAME)
        self.pkg_psi = SPSPkg.objects.create(creator=user, sps_pkg_name=self.NAME)
        self.pkg_scl.save_file(f"{self.NAME}.zip", b"scl")
        self.pkg_psi.save_file(f"{self.NAME}.zip", b"psi")

    def read(self, pkg):
        with open(SPSPkg.objects.get(pk=pkg.pk).file.path, "rb") as fp:
            return fp.read()

    def test_update_keeps_the_package_of_the_other_collection(self):
        self.assertNotEqual(self.pkg_scl.file.name, self.pkg_psi.file.name)

        self.pkg_psi.save_file(f"{self.NAME}.zip", b"psi 2")

        self.assertEqual(b"scl", self.read(self.pkg_scl))
        self.assertEqual(b"psi 2", self.read(self.pkg_psi))

    def test_update_does_not_accumulate_files(self):
        for content in (b"psi 2", b"psi 3"):
            with self.captureOnCommitCallbacks(execute=True):
                self.pkg_psi.save_file(f"{self.NAME}.zip", content)

        folder = os.path.dirname(self.pkg_psi.file.path)
        self.assertEqual(2, len(os.listdir(folder)))


class SPSPkgComponentTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="testuser", password="password")
        self.pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name="pkg-01")
        self.lang = Language.objects.create(creator=self.user, code2="pt")

    def test_autocomplete_and_data(self):
        component = SPSPkgComponent.objects.create(
            creator=self.user,
            sps_pkg=self.pkg,
            basename="image.jpg",
            uri="http://example.com/image.jpg",
            component_type="asset",
            lang=self.lang,
            xml_elem_id="img1",
        )
        self.assertIn("pkg-01", component.autocomplete_label())
        self.assertIn("image.jpg", component.autocomplete_label())
        
        data = component.data
        self.assertEqual(data["basename"], "image.jpg")
        self.assertEqual(data["lang"], "pt")

    def test_get_classmethod(self):
        comp = SPSPkgComponent.objects.create(
            creator=self.user,
            sps_pkg=self.pkg,
            basename="graphic.png",
            uri="http://example.com/graphic.png",
        )
        self.assertEqual(SPSPkgComponent.get(sps_pkg=self.pkg, uri="http://example.com/graphic.png"), comp)
        self.assertEqual(SPSPkgComponent.get(sps_pkg=self.pkg, basename="graphic.png"), comp)
        with self.assertRaises(ValueError):
            SPSPkgComponent.get()

    @patch("package.models.Language.get_or_create")
    def test_create_or_update(self, mock_lang_get_or_create):
        mock_lang_get_or_create.return_value = self.lang

        comp = SPSPkgComponent.create_or_update(
            user=self.user,
            sps_pkg=self.pkg,
            uri="http://example.com/file.pdf",
            basename="file.pdf",
            component_type="rendition",
            lang="pt",
        )

        self.assertEqual(comp.sps_pkg, self.pkg)
        self.assertEqual(comp.basename, "file.pdf")
        self.assertEqual(comp.creator, self.user)

        comp_updated = SPSPkgComponent.create_or_update(
            user=self.user,
            sps_pkg=self.pkg,
            uri="http://example.com/file.pdf",
            basename="file.pdf",
            component_type="updated_rendition",
        )
        self.assertEqual(comp_updated.id, comp.id)
        self.assertEqual(comp_updated.updated_by, self.user)
        self.assertEqual(comp_updated.component_type, "updated_rendition")


class SPSPkgTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="pkguser", password="password")
        self.pkg = SPSPkg.objects.create(
            creator=self.user,
            sps_pkg_name="sps-12345-v1",
            registered_in_core=True,
            texts={"xml_langs": ["en"], "pdf_langs": ["en"]},
        )

    def test_fix_sps_pkg_name(self):
        with patch.object(SPSPkg, "xml_with_pre", new_callable=PropertyMock) as mock_xml_pre:
            mock_obj = MagicMock()
            mock_obj.sps_pkg_name = "sps-12345-v2"
            mock_xml_pre.return_value = mock_obj

            res = self.pkg.fix_sps_pkg_name(save=True)
            self.assertTrue(res)
            self.assertEqual(self.pkg.sps_pkg_name, "sps-12345-v2")

    def test_raises_type_error(self):
        with self.assertRaises(TypeError):
            SPSPkg.get(sps_pkg_name="sps-12345-v1")

    def test_get_method_single_object(self):
        found = SPSPkg.get_unlinked_by_sps_pkg_name("sps-12345-v1")
        self.assertEqual(found, self.pkg)

    def test_validate(self):
        self.pkg.texts = {"xml_langs": ["pt", "en"], "pdf_langs": ["pt", "en"]}
        self.pkg.validate(save=True)
        self.assertTrue(self.pkg.valid_texts)

        self.pkg.texts = {"xml_langs": ["pt", "en"], "pdf_langs": ["pt"]}
        self.pkg.validate(save=True)
        self.assertFalse(self.pkg.valid_texts)

    def test_subdir_property(self):
        self.pkg.sps_pkg_name = "123456789-extra-path"
        self.assertEqual(self.pkg.subdir, os.path.join("123456789", "extra/path"))

    def make_ppx_in_collections(self, *collection_acrons):
        """Documento (PidProviderXML) com as coleções do periódico"""
        ppx = PidProviderXML.objects.create(creator=self.user)
        for acron in collection_acrons:
            ppx.collections.add(
                Collection.objects.get_or_create(
                    acron=acron, defaults={"creator": self.user}
                )[0]
            )
        return ppx

    def make_linked_sps_pkg(self, acron, sps_pkg_name, ppx):
        return make_sps_pkg(
            make_collection_pid_v2(self.user, acron=acron, ppx=ppx),
            creator=self.user,
            sps_pkg_name=sps_pkg_name,
        )

    def test_subdir_ppx_in_one_collection_has_no_collection_prefix(self):
        ppx = self.make_ppx_in_collections("scl")
        Collection.objects.create(acron="spa", creator=self.user)
        sps_pkg = self.make_linked_sps_pkg("scl", "0034-8910-rsp-48-02-0123", ppx)
        self.assertEqual(sps_pkg.subdir, "0034-8910/rsp/48/02/0123")

    def test_subdir_ppx_in_more_than_one_collection_has_collection_root(self):
        ppx = self.make_ppx_in_collections("scl", "spa")
        sps_pkg = self.make_linked_sps_pkg("spa", "0034-8910-rsp-48-02-0123", ppx)
        self.assertEqual(sps_pkg.subdir, "spa/0034-8910/rsp/48/02/0123")

    def test_subdir_ppx_in_more_than_one_collection_does_not_collide(self):
        ppx = self.make_ppx_in_collections("scl", "spa")
        name = "0034-8910-rsp-48-02-0123"
        scl = self.make_linked_sps_pkg("scl", name, ppx)
        spa = self.make_linked_sps_pkg("spa", name, ppx)
        self.assertEqual(scl.subdir, "scl/0034-8910/rsp/48/02/0123")
        self.assertEqual(spa.subdir, "spa/0034-8910/rsp/48/02/0123")

    def test_subdir_without_collection_keeps_legacy_route(self):
        ppx = self.make_ppx_in_collections("scl", "spa")
        self.pkg.ppx = ppx
        self.pkg.sps_pkg_name = "0034-8910-rsp-48-02-0123"
        self.assertEqual(self.pkg.subdir, "0034-8910/rsp/48/02/0123")

    @patch("package.models.minio_push_file_content")
    def test_upload_to_the_cloud(self, mock_push):
        mock_push.return_value = {"uri": "http://minio.local/file.png"}
        mock_minio = MagicMock()

        res = self.pkg.upload_to_the_cloud(
            user=self.user,
            minio=mock_minio,
            filename="test.png",
            ext=".png",
            content=b"bytes",
            component_type="asset",
        )

        self.assertEqual(res["uri"], "http://minio.local/file.png")
        self.assertTrue(SPSPkgComponent.objects.filter(basename="test.png").exists())

    @patch.object(SPSPkg, "upload_to_the_cloud")
    def test_upload_xml_to_the_cloud(self, mock_upload):
        mock_upload.return_value = {"uri": "http://minio.local/file.xml"}
        
        mock_xml_pre = MagicMock()
        mock_xml_pre.xmltree = MagicMock()
        mock_xml_pre.tostring.return_value = "<xml/>"
        
        mock_minio = MagicMock()

        res = self.pkg.upload_xml_to_the_cloud(self.user, mock_minio, mock_xml_pre)
        self.assertEqual(self.pkg.xml_uri, "http://minio.local/file.xml")
        self.assertEqual(res, {"items": [{"uri": "http://minio.local/file.xml"}]})

    @patch.object(SPSPkg, "xml_with_pre", new_callable=PropertyMock)
    def test_pub_date(self, mock_xml_pre):
        mock_obj = MagicMock()
        mock_obj.article_publication_date = "2023-05-20"
        mock_xml_pre.return_value = mock_obj

        self.assertEqual(self.pkg.pub_date, "2023-05-20")

        mock_obj.article_publication_date = "2023-05"
        mock_obj.get_complete_publication_date.return_value = "2023-05-15"
        self.assertEqual(self.pkg.pub_date, "2023-05-15")

    def test_data_of_the_document_in_the_collection(self):
        self.assertIsNone(self.pkg.pid_v3)
        self.assertIsNone(self.pkg.pid_v2)
        self.assertIsNone(self.pkg.ppx)
        self.assertIsNone(self.pkg.collection)

        self.pkg.set_collection_pid_v2(
            make_collection_pid_v2(
                self.user, "psi", pid_v2="S1678-51772009000300003", v3="v3-00001"
            )
        )
        self.pkg.save()
        self.pkg.refresh_from_db()

        self.assertEqual(self.pkg.pid_v3, "v3-00001")
        self.assertEqual(self.pkg.pid_v2, "S1678-51772009000300003")
        self.assertEqual(self.pkg.ppx_id, self.pkg.collection_pid_v2.pid_provider_xml_id)
        self.assertEqual(self.pkg.collection.acron, "psi")
        self.assertEqual(self.pkg.data["collection"], "psi")

    def test_get_does_not_fall_back_to_the_package_name(self):
        # collection_pid_v2 sem pacote; a busca pelo nome é explícita
        other = make_collection_pid_v2(self.user)
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.get(other)
        self.assertEqual(
            SPSPkg.get_unlinked_by_sps_pkg_name("sps-12345-v1"), self.pkg
        )

    def test_get_method_does_not_exist(self):
        # pacote já vinculado a outro documento na coleção não é encontrado
        # pelo nome
        self.pkg.collection_pid_v2 = make_collection_pid_v2(self.user)
        self.pkg.save()
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.get_unlinked_by_sps_pkg_name("sps-12345-v1")

    def test_get_method_multiple_objects_returns_most_recent(self):
        second = SPSPkg.objects.create(creator=self.user, sps_pkg_name="sps-12345-v1")
        found = SPSPkg.get_unlinked_by_sps_pkg_name("sps-12345-v1")
        self.assertEqual(found, second)


class SPSPkgSearchByPpxIdTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="searchppxuser", password="pass"
        )
        self.registered_ppx = PidProviderXML.objects.create(creator=self.user)
        self.pkg_with_ppx = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="pkg-with-ppx",
            collection_pid_v2=make_collection_pid_v2(
                self.user, "scl", ppx=self.registered_ppx
            ),
        )

    def test_returns_single_match(self):
        found = SPSPkg.search_by_ppx_id(self.registered_ppx.id)
        self.assertEqual(found, self.pkg_with_ppx)

    def test_returns_most_recent_on_multiple_matches(self):
        # o mesmo documento em outra coleção
        newer = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="pkg-with-ppx-2",
            collection_pid_v2=make_collection_pid_v2(
                self.user, "psi", ppx=self.registered_ppx
            ),
        )
        found = SPSPkg.search_by_ppx_id(self.registered_ppx.id)
        self.assertEqual(found, newer)

    def test_raises_does_not_exist_when_sps_pkg_and_pid_provider_are_not_related(self):
        SPSPkg.objects.create(creator=self.user, sps_pkg_name="pkg-null-ppx")
        other_ppx = PidProviderXML.objects.create(creator=self.user)
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.search_by_ppx_id(other_ppx.id)


class SPSPkgSearchByIdentifiersTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="searchiduser", password="pass"
        )
        self.pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name="sps-1")

    def test_raises_value_error_without_any_identifier(self):
        with self.assertRaises(ValueError):
            SPSPkg.search_by_identifiers()

    def test_returns_single_match(self):
        found = SPSPkg.search_by_identifiers(sps_pkg_name="sps-1")
        self.assertEqual(found, self.pkg)

    def test_raises_does_not_exist_when_no_match(self):
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.search_by_identifiers(sps_pkg_name="nonexistent")

    def test_multiple_matches_with_same_identification_returns_most_recent(self):
        newer = SPSPkg.objects.create(creator=self.user, sps_pkg_name="sps-1")
        found = SPSPkg.search_by_identifiers(sps_pkg_name="sps-1")
        self.assertEqual(found, newer)

    def test_multiple_matches_with_different_identification_raises_custom_exception(self):
        SPSPkg.objects.create(creator=self.user, sps_pkg_name="sps-2")
        with self.assertRaises(SPSPkgMultipleObjectReturnedException):
            SPSPkg.search_by_identifiers(
                sps_pkg_name="sps-1", pkg_name_list=["sps-1", "sps-2"]
            )


class SPSPkgGetTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="getuser", password="pass"
        )
        self.collection_pid_v2 = make_collection_pid_v2(self.user)

    def test_get_raises_does_not_exist_without_collection_pid_v2(self):
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.get(None)

    def test_get_finds_by_collection_pid_v2_first(self):
        pkg = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="pkg-a",
            collection_pid_v2=self.collection_pid_v2,
        )
        found = SPSPkg.get(self.collection_pid_v2)
        self.assertEqual(found, pkg)

    def test_get_unlinked_by_sps_pkg_name(self):
        pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name="pkg-b")
        found = SPSPkg.get_unlinked_by_sps_pkg_name("pkg-b")
        self.assertEqual(found, pkg)

    def test_get_unlinked_by_sps_pkg_name_requires_sps_pkg_name(self):
        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.get_unlinked_by_sps_pkg_name(None)


class SPSPkgAddPpxTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="testuser", password="pass"
        )
        self.registered_ppx = PidProviderXML.objects.create(creator=self.user)
        self.collection = Collection.objects.create(creator=self.user, acron="scl")
        self.sps_pkg = SPSPkg.objects.create(
            sps_pkg_name="1234-5678-2024-01-01-0001",
            file="fake/path.zip",
            creator=self.user,
        )
        # coleção (única) dos ArticleProc do pacote
        patcher = patch(
            "package.collection_pid_v2_completion.get_article_proc_of_unique_collection",
            return_value=Mock(
                collection=self.collection,
                collection_id=self.collection.id,
                pid=None,
                issue_proc=None,
            ),
        )
        self.mock_collection = patcher.start()
        self.addCleanup(patcher.stop)

    def registered(self):
        return (
            {
                "ppx_id": self.registered_ppx.id,
                "v3": "v3-registered",
                "v2": "S1234-56782024000100001",
            },
        )

    @patch("package.models.pid_provider_app.is_registered_xml_zip")
    def test_add_ppx_success_saves_by_default(self, mock_is_registered):
        mock_is_registered.return_value = self.registered()

        response = self.sps_pkg.add_ppx(self.user, save=True)

        self.assertIsNone(response)
        self.sps_pkg.refresh_from_db()
        self.assertEqual(self.sps_pkg.ppx_id, self.registered_ppx.id)
        self.assertEqual(self.sps_pkg.collection, self.collection)
        self.assertEqual(self.sps_pkg.pid_v2, "S1234-56782024000100001")
        self.assertEqual(self.sps_pkg.pid_v3, "v3-registered")
        self.assertEqual(
            self.sps_pkg.collection_pid_v2.pid_provider_xml, self.registered_ppx
        )

    @patch("package.models.pid_provider_app.is_registered_xml_zip")
    def test_add_ppx_with_save_false_does_not_persist(self, mock_is_registered):
        mock_is_registered.return_value = self.registered()

        response = self.sps_pkg.add_ppx(self.user, save=False)

        self.assertIsNone(response)
        self.assertEqual(self.sps_pkg.ppx_id, self.registered_ppx.id)

        self.sps_pkg.refresh_from_db()
        self.assertIsNone(self.sps_pkg.ppx_id)
        self.assertIsNone(self.sps_pkg.collection_pid_v2)

    @patch("package.models.pid_provider_app.is_registered_xml_zip")
    def test_add_ppx_reuses_the_document_in_the_collection(self, mock_is_registered):
        existing = make_collection_pid_v2(
            self.user, "scl", ppx=self.registered_ppx, pid_v2="registered"
        )
        mock_is_registered.return_value = self.registered()

        self.sps_pkg.add_ppx(self.user, save=True)

        self.assertEqual(self.sps_pkg.collection_pid_v2, existing)
        self.assertEqual(self.sps_pkg.pid_v2, "registered")

    @patch("package.models.pid_provider_app.is_registered_xml_zip")
    def test_add_ppx_failure_returns_registered_and_does_not_set_ppx(
        self, mock_is_registered
    ):
        mock_is_registered.return_value = ({"error": "xml not found"},)

        response = self.sps_pkg.add_ppx(self.user, save=False)

        self.assertEqual(response, {"error": "xml not found"})
        self.assertIsNone(self.sps_pkg.ppx_id)

    @patch("package.models.pid_provider_app.is_registered_xml_zip")
    def test_add_ppx_without_collection_sets_ppx_but_does_not_link(
        self, mock_is_registered
    ):
        # pacote de ArticleProc de mais de uma coleção
        self.mock_collection.return_value = None
        mock_is_registered.return_value = self.registered()

        response = self.sps_pkg.add_ppx(self.user, save=True)

        self.assertIn("error_msg", response)
        self.sps_pkg.refresh_from_db()
        self.assertEqual(self.sps_pkg.ppx_id, self.registered_ppx.id)
        self.assertIsNone(self.sps_pkg.collection_pid_v2)


class SPSPkgCompletePpxTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="testuser2", password="pass"
        )
        self.collection_pid_v2 = make_collection_pid_v2(self.user)
        self.pkg_ok = SPSPkg.objects.create(
            sps_pkg_name="pkg-ok", file="fake/ok.zip", creator=self.user,
        )
        self.pkg_fail = SPSPkg.objects.create(
            sps_pkg_name="pkg-fail", file="fake/fail.zip", creator=self.user,
        )
        self.pkg_error = SPSPkg.objects.create(
            sps_pkg_name="pkg-error", file="fake/error.zip", creator=self.user,
        )

    @patch.object(SPSPkg, "add_ppx", autospec=True)
    def test_complete_ppx_calls_add_ppx_with_save(self, mock_add_ppx):
        def fake_add_ppx(self_pkg, user, save=False):
            self.assertTrue(save)
            if self_pkg.sps_pkg_name == "pkg-ok":
                self_pkg.set_collection_pid_v2(self.collection_pid_v2)
                self_pkg.save()
                return None
            if self_pkg.sps_pkg_name == "pkg-error":
                raise Exception("boom")
            return {"error": "not registered"}

        mock_add_ppx.side_effect = fake_add_ppx

        response = SPSPkg.complete_ppx(user=self.user, pkg_name_substr="pkg-")

        self.assertIn("pkg-ok", response["success"])
        self.assertEqual(len(response["failures"]), 2)

        failure_names = [f["name"] for f in response["failures"]]
        self.assertIn("pkg-fail", failure_names)
        self.assertIn("pkg-error", failure_names)

        self.pkg_ok.refresh_from_db()
        self.assertEqual(self.pkg_ok.collection_pid_v2, self.collection_pid_v2)

    @patch.object(SPSPkg, "add_ppx", autospec=True)
    def test_complete_ppx_traceback_included_on_exception(self, mock_add_ppx):
        mock_add_ppx.side_effect = Exception("boom")

        response = SPSPkg.complete_ppx(
            user=self.user, sps_pkg_id_list=[self.pkg_error.id]
        )

        self.assertEqual(len(response["failures"]), 1)
        failure = response["failures"][0]
        self.assertEqual(failure["name"], "pkg-error")
        self.assertIn("boom", failure["response"])

    def test_complete_ppx_filters_by_sps_pkg_id_list(self):
        with patch.object(SPSPkg, "add_ppx", autospec=True) as mock_add_ppx:
            mock_add_ppx.return_value = None
            SPSPkg.complete_ppx(user=self.user, sps_pkg_id_list=[self.pkg_ok.id])

        called_pks = [call.args[0].id for call in mock_add_ppx.call_args_list]
        self.assertEqual(called_pks, [self.pkg_ok.id])

    def test_complete_ppx_filters_by_pkg_name_substr(self):
        with patch.object(SPSPkg, "add_ppx", autospec=True) as mock_add_ppx:
            mock_add_ppx.return_value = None
            SPSPkg.complete_ppx(user=self.user, pkg_name_substr="fail")

        called_names = [call.args[0].sps_pkg_name for call in mock_add_ppx.call_args_list]
        self.assertEqual(called_names, ["pkg-fail"])

    def test_complete_ppx_skips_items_that_already_have_ppx(self):
        pkg_with_ppx = make_sps_pkg(
            sps_pkg_name="pkg-has-ppx",
            file="fake/has.zip",
            creator=self.user,
            collection_pid_v2=make_collection_pid_v2(self.user, "psi"),
        )

        with patch.object(SPSPkg, "add_ppx", autospec=True) as mock_add_ppx:
            mock_add_ppx.return_value = None
            SPSPkg.complete_ppx(user=self.user, pkg_name_substr="pkg-")

        called_ids = [call.args[0].id for call in mock_add_ppx.call_args_list]
        self.assertNotIn(pkg_with_ppx.id, called_ids)

    def test_complete_ppx_links_package_with_ppx_without_pid_provider(self):
        # pacote com ppx, mas sem vínculo: não consulta o pid provider
        ppx = PidProviderXML.objects.create(creator=self.user, v3="v3-ppx")
        pkg = SPSPkg.objects.create(
            sps_pkg_name="pkg-ppx", file="fake/ppx.zip", creator=self.user, ppx=ppx
        )
        collection = Collection.objects.get(acron="scl")
        make_article_proc(self.user, collection, sps_pkg=pkg, pid="S0001")

        with patch.object(SPSPkg, "add_ppx", autospec=True) as mock_add_ppx:
            response = SPSPkg.complete_ppx(user=self.user, sps_pkg_id_list=[pkg.id])

        mock_add_ppx.assert_not_called()
        self.assertEqual(response["success"], ["pkg-ppx"])
        pkg.refresh_from_db()
        self.assertEqual(pkg.collection, collection)


# ============================================================
# SPSPkg.fix_sps_pkg_names()
# ============================================================


class SPSPkgFixSpsPkgNamesTestCase(TestCase):
    """Testes para SPSPkg.fix_sps_pkg_names() (correção em lote).

    O método consulta os SPSPkg candidatos (por nome na lista, ou sem nome
    mas com o pid_v2/pid_v3 informado), chama fix_sps_pkg_name() (sem save)
    em cada um, e persiste via bulk_update apenas os que de fato mudaram.
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="fixnamesuser", password="pass"
        )
        self.pkg_changed = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="old-name",
            collection_pid_v2=make_collection_pid_v2(
                self.user, pid_v2="v2-1", v3="v3-1"
            ),
        )
        self.pkg_unchanged = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="same-name",
            collection_pid_v2=make_collection_pid_v2(
                self.user, pid_v2="v2-2", v3="v3-2"
            ),
        )
        self.pkg_without_name = make_sps_pkg(
            creator=self.user,
            collection_pid_v2=make_collection_pid_v2(
                self.user, "psi", pid_v2="v2-3", v3="v3-1"
            ),
        )

    def test_updates_only_items_whose_name_actually_changes(self):
        def fake_fix(self_pkg):
            if self_pkg.pid_v3 == "v3-1":
                self_pkg.sps_pkg_name = "new-name"
                return True
            return False

        with patch.object(SPSPkg, "fix_sps_pkg_name", autospec=True) as mock_fix:
            mock_fix.side_effect = fake_fix

            total = SPSPkg.fix_sps_pkg_names(
                pid_v3="v3-1",
                pid_v2="v2-1",
                pkg_name_list=["old-name", "same-name"],
            )

        # old-name (pela lista) e o sem nome (pelo pid_v3)
        self.assertEqual(total, 2)
        self.pkg_changed.refresh_from_db()
        self.pkg_unchanged.refresh_from_db()
        self.pkg_without_name.refresh_from_db()
        self.assertEqual(self.pkg_changed.sps_pkg_name, "new-name")
        self.assertEqual(self.pkg_unchanged.sps_pkg_name, "same-name")
        self.assertEqual(self.pkg_without_name.sps_pkg_name, "new-name")

    def test_returns_zero_and_skips_bulk_update_when_nothing_changes(self):
        with patch.object(
            SPSPkg, "fix_sps_pkg_name", autospec=True, return_value=False
        ), patch.object(SPSPkg.objects, "bulk_update") as mock_bulk_update:
            total = SPSPkg.fix_sps_pkg_names(
                pid_v3="v3-1",
                pid_v2="v2-1",
                pkg_name_list=["old-name", "same-name"],
            )

        self.assertEqual(total, 0)
        mock_bulk_update.assert_not_called()


# ============================================================
# SPSPkg.exclude_invalid_records() (wrapper)
# ============================================================


class SPSPkgExcludeInvalidRecordsTestCase(unittest.TestCase):
    """Testes para o wrapper exclude_invalid_records()."""

    def test_wrapper_catches_exceptions(self):
        with patch.object(
            SPSPkg, "_exclude_invalid_records", side_effect=Exception("boom")
        ):
            result = SPSPkg.exclude_invalid_records(
                Mock(), "0034-777220210006", True, True
            )
        self.assertIn("error", result)
        self.assertEqual(result["error"], "boom")
        self.assertIn("traceback", result)

    def test_wrapper_returns_inner_result_on_success(self):
        expected = {"total_deleted_items": 0}
        with patch.object(
            SPSPkg, "_exclude_invalid_records", return_value=expected
        ):
            result = SPSPkg.exclude_invalid_records(
                Mock(), "0034-777220210006", True, True
            )
        self.assertEqual(result, expected)


# ============================================================
# SPSPkg._exclude_invalid_records()
# ============================================================


class SPSPkgExcludeInvalidRecordsInternalTestCase(unittest.TestCase):
    """Testes para SPSPkg._exclude_invalid_records().

    Fluxo atual:
    1. `cls.select_by_pid_v2_prefix(f"S{issue_pid}")` -> queryset base.
    2. pacotes com ppx ainda não vinculados ao documento na coleção são
       vinculados (complete_collection_pid_v2).
    3. `sps_pkgs.filter(ppx__isnull=True)` -> SPSPkg sem ppx, removidos via
       delete_related_items; se algo foi deletado, sps_pkgs é reconsultado.
    4. pares (ppx, coleção) repetidos -> duplicados; pacotes que continuam
       sem vínculo (coleção ambígua) não são avaliados.
    4. Para cada par duplicado: mantém o mais recente e remove os demais via
       delete_related_items.
    """

    @patch.object(SPSPkg, "delete_related_items")
    @patch.object(SPSPkg, "select_by_pid_v2_prefix")
    def test_no_missing_ppx_and_no_duplicates(self, mock_objects, mock_delete_related):
        sps_pkgs_qs = MagicMock()
        sps_pkgs_qs.count.return_value = 5

        empty_qs = MagicMock()
        empty_qs.__bool__.return_value = False
        sps_pkgs_qs.filter.return_value = empty_qs
        sps_pkgs_qs.values.return_value.annotate.return_value.filter.return_value.values_list.return_value = []

        mock_objects.return_value = sps_pkgs_qs

        result = SPSPkg._exclude_invalid_records(
            Mock(), "0034-777220210006",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=True,
        )

        self.assertEqual(result["total_sps_pkgs"], 5)
        self.assertEqual(result["total_deleted_items"], 0)
        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["duplicated_items"], [])
        self.assertNotIn("total_delete_sps_pkg_which_ppx_is_missing", result)
        mock_delete_related.assert_not_called()

    @patch.object(SPSPkg, "delete_related_items", return_value=(3, {}))
    @patch.object(SPSPkg, "select_by_pid_v2_prefix")
    def test_deletes_sps_pkg_missing_ppx_and_requeries(
        self, mock_objects, mock_delete_related
    ):
        first_qs = MagicMock()
        first_qs.count.return_value = 5
        to_delete_qs = MagicMock()
        to_delete_qs.__bool__.return_value = True
        first_qs.filter.return_value = to_delete_qs

        second_qs = MagicMock()
        second_qs.count.return_value = 2
        second_qs.values.return_value.annotate.return_value.filter.return_value.values_list.return_value = []

        mock_objects.side_effect = [first_qs, second_qs]

        result = SPSPkg._exclude_invalid_records(
            Mock(), "0034-777220210006",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=False,
        )

        self.assertEqual(mock_objects.call_count, 2)
        mock_delete_related.assert_called_once_with(to_delete_qs)
        self.assertEqual(result["total_sps_pkgs"], 5)
        self.assertEqual(result["total_delete_sps_pkg_which_ppx_is_missing"], 3)
        self.assertEqual(result["total_deleted_items"], 3)

    @patch.object(SPSPkg, "delete_related_items", side_effect=Exception("db error"))
    @patch.object(SPSPkg, "select_by_pid_v2_prefix")
    def test_captures_exception_when_deleting_missing_ppx(
        self, mock_objects, mock_delete_related
    ):
        sps_pkgs_qs = MagicMock()
        sps_pkgs_qs.count.return_value = 5
        to_delete_qs = MagicMock()
        to_delete_qs.__bool__.return_value = True
        sps_pkgs_qs.filter.return_value = to_delete_qs
        sps_pkgs_qs.values.return_value.annotate.return_value.filter.return_value.values_list.return_value = []

        mock_objects.return_value = sps_pkgs_qs

        result = SPSPkg._exclude_invalid_records(
            Mock(), "0034-777220210006",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=True,  # necessário p/ "exceptions" existir no dict
        )

        self.assertEqual(len(result["exceptions"]), 1)
        self.assertEqual(
            result["exceptions"][0]["action"], "deleting due to missing ppx"
        )
        self.assertEqual(result["total_deleted_items"], 0)
        self.assertNotIn("total_delete_sps_pkg_which_ppx_is_missing", result)

    @patch.object(SPSPkg, "delete_related_items", return_value=(2, {}))
    @patch.object(SPSPkg, "select_by_pid_v2_prefix")
    def test_removes_duplicated_ppx_keeping_the_chosen_one(
        self, mock_objects, mock_delete_related
    ):
        sps_pkgs_qs = MagicMock()
        sps_pkgs_qs.count.return_value = 3

        no_missing_qs = MagicMock()
        no_missing_qs.__bool__.return_value = False

        duplicados_qs = MagicMock()
        duplicados_qs.filter.return_value = duplicados_qs
        duplicados_qs.order_by.return_value = duplicados_qs
        duplicados_qs.count.return_value = 3
        keep = Mock()
        keep.id = 10
        duplicados_qs.first.return_value = keep
        remover_qs = MagicMock()
        duplicados_qs.exclude.return_value = remover_qs

        def filter_side_effect(**kwargs):
            if kwargs == {"ppx__isnull": False, "collection_pid_v2__isnull": True}:
                # nenhum pacote a vincular
                return []
            if kwargs == {"ppx__isnull": True}:
                return no_missing_qs
            if kwargs == {"ppx__isnull": False, "collection_pid_v2__isnull": False}:
                # somente os pacotes vinculados são avaliados por duplicidade
                return sps_pkgs_qs
            if "ppx_id" in kwargs:
                return duplicados_qs
            raise AssertionError(f"filter inesperado: {kwargs}")

        sps_pkgs_qs.filter.side_effect = filter_side_effect
        # duplicado é o par (ppx, coleção) repetido
        sps_pkgs_qs.values.return_value.annotate.return_value.filter.return_value.values_list.return_value = [(99, 5)]

        mock_objects.return_value = sps_pkgs_qs

        result = SPSPkg._exclude_invalid_records(
            Mock(), "0034-777220210006",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=True,
        )

        sps_pkgs_qs.values.assert_called_once_with(
            "ppx_id",
            "collection_pid_v2__collection_id",
        )
        sps_pkgs_qs.filter.assert_any_call(
            ppx_id=99, collection_pid_v2__collection_id=5
        )
        duplicados_qs.exclude.assert_called_once_with(id=10)
        mock_delete_related.assert_called_once_with(remover_qs)

        self.assertEqual(len(result["duplicated_items"]), 1)
        item = result["duplicated_items"][0]
        self.assertEqual(item["value"], (99, 5))
        self.assertEqual(item["total"], 3)
        self.assertEqual(item["total_deleted"], 2)
        self.assertEqual(result["total_deleted_items"], 2)
        self.assertEqual(result["exceptions"], [])

    @patch.object(SPSPkg, "delete_related_items")
    @patch.object(SPSPkg, "select_by_pid_v2_prefix")
    def test_captures_exception_during_duplicate_removal(
        self, mock_objects, mock_delete_related
    ):
        sps_pkgs_qs = MagicMock()
        sps_pkgs_qs.count.return_value = 3

        no_missing_qs = MagicMock()
        no_missing_qs.__bool__.return_value = False

        def filter_side_effect(**kwargs):
            if kwargs == {"ppx__isnull": False, "collection_pid_v2__isnull": True}:
                return []
            if kwargs == {"ppx__isnull": True}:
                return no_missing_qs
            if kwargs == {"ppx__isnull": False, "collection_pid_v2__isnull": False}:
                # somente os pacotes vinculados são avaliados por duplicidade
                return sps_pkgs_qs
            raise Exception("boom")

        sps_pkgs_qs.filter.side_effect = filter_side_effect
        sps_pkgs_qs.values.return_value.annotate.return_value.filter.return_value.values_list.return_value = [(99, 5)]

        mock_objects.return_value = sps_pkgs_qs

        result = SPSPkg._exclude_invalid_records(
            Mock(), "0034-777220210006",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=True,
        )

        self.assertEqual(len(result["exceptions"]), 1)
        self.assertEqual(result["exceptions"][0]["action"], "removing duplicity")
        self.assertEqual(result["exceptions"][0]["item"], (99, 5))
        mock_delete_related.assert_not_called()
        self.assertEqual(result["total_deleted_items"], 0)


class SPSPkgDeleteRelatedItemsTestCase(unittest.TestCase):
    """Testes para SPSPkg.delete_related_items()."""

    @patch("package.models.SPSPkgComponent")
    def test_deletes_components_and_returns_queryset_delete_result(
        self, mock_component
    ):
        mock_qs = MagicMock()
        mock_qs.delete.return_value = (3, {"package.SPSPkg": 3})

        result = SPSPkg.delete_related_items(mock_qs)

        mock_component.objects.filter.assert_called_once_with(sps_pkg__in=mock_qs)
        mock_component.objects.filter.return_value.delete.assert_called_once()
        mock_qs.delete.assert_called_once()
        self.assertEqual(result, (3, {"package.SPSPkg": 3}))


if __name__ == "__main__":
    unittest.main()


class SPSPkgByCollectionTestCase(TestCase):
    """
    Artigo presente em mais de uma coleção: o mesmo ppx (pid_v3) tem um
    SPSPkg por coleção (CollectionPidV2), pois o XML difere por coleção
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="bycollectionuser", password="pass"
        )
        self.scl = Collection.objects.create(creator=self.user, acron="scl")
        self.psi = Collection.objects.create(creator=self.user, acron="psi")
        self.ppx = PidProviderXML.objects.create(creator=self.user, v3="v3-same")

    def _create_or_update(self, collection, pid_v2, sps_pkg_name, current_sps_pkg=None):
        collection_pid_v2 = SPSPkg.get_collection_pid_v2(
            self.user, self.ppx.id, collection, pid_v2=pid_v2, journal_acron="x"
        )
        return SPSPkg._create_or_update(
            user=self.user,
            sps_pkg_name=sps_pkg_name,
            registered_in_core=True,
            pkg_name_list=[sps_pkg_name],
            collection_pid_v2=collection_pid_v2,
            current_sps_pkg=current_sps_pkg,
        )

    def test_same_ppx_creates_one_sps_pkg_per_collection(self):
        scl_pkg = self._create_or_update(self.scl, "S0103-65642009000300003", "0103-6564-pusp-20-3-1")
        psi_pkg = self._create_or_update(self.psi, "S1678-51772009000300003", "1678-5177-psicousp-20-3-1")

        self.assertNotEqual(scl_pkg.id, psi_pkg.id)
        scl_pkg.refresh_from_db()
        self.assertEqual(scl_pkg.collection, self.scl)
        self.assertEqual(scl_pkg.pid_v2, "S0103-65642009000300003")
        self.assertEqual(scl_pkg.pid_v3, "v3-same")
        self.assertEqual(psi_pkg.collection, self.psi)
        self.assertEqual(psi_pkg.pid_v2, "S1678-51772009000300003")
        self.assertEqual(
            SPSPkg.objects.filter(
                collection_pid_v2__pid_provider_xml__v3="v3-same"
            ).count(),
            2,
        )

    def test_get_collection_pid_v2_requires_ppx_and_collection(self):
        self.assertIsNone(SPSPkg.get_collection_pid_v2(self.user, None, self.scl))
        self.assertIsNone(SPSPkg.get_collection_pid_v2(self.user, self.ppx.id, None))

    def test_get_collection_pid_v2_keeps_registered_data(self):
        first = SPSPkg.get_collection_pid_v2(
            self.user, self.ppx.id, self.scl, pid_v2="registered"
        )
        second = SPSPkg.get_collection_pid_v2(
            self.user, self.ppx.id, self.scl, pid_v2="other"
        )
        self.assertEqual(first, second)
        second.refresh_from_db()
        self.assertEqual(second.pid_v2, "registered")

    def test_updates_sps_pkg_of_the_same_collection(self):
        first = self._create_or_update(self.scl, "S0103-65642009000300003", "0103-6564-pusp-20-3-1")
        second = self._create_or_update(self.scl, "S0103-65642009000300003", "0103-6564-pusp-20-3-1")
        self.assertEqual(first.id, second.id)

    def test_search_by_ppx_id_filters_by_collection(self):
        scl_pkg = self._create_or_update(self.scl, "S0103-65642009000300003", "0103-6564-pusp-20-3-1")
        psi_pkg = self._create_or_update(self.psi, "S1678-51772009000300003", "1678-5177-psicousp-20-3-1")
        self.assertEqual(SPSPkg.search_by_ppx_id(self.ppx.id, self.scl), scl_pkg)
        self.assertEqual(SPSPkg.search_by_ppx_id(self.ppx.id, self.psi), psi_pkg)

    def test_reuses_current_sps_pkg_without_collection(self):
        # pacote migrado antes da separação por coleção
        legacy = SPSPkg.objects.create(creator=self.user, sps_pkg_name="legacy")
        obj = self._create_or_update(
            self.psi, "S1678-51772009000300003", "1678-5177-psicousp-20-3-1",
            current_sps_pkg=legacy,
        )
        self.assertEqual(obj.id, legacy.id)
        self.assertEqual(obj.collection, self.psi)

    def test_does_not_reuse_current_sps_pkg_of_another_collection(self):
        scl_pkg = self._create_or_update(self.scl, "S0103-65642009000300003", "0103-6564-pusp-20-3-1")
        psi_pkg = self._create_or_update(
            self.psi, "S1678-51772009000300003", "1678-5177-psicousp-20-3-1",
            current_sps_pkg=scl_pkg,
        )
        self.assertNotEqual(psi_pkg.id, scl_pkg.id)
        scl_pkg.refresh_from_db()
        self.assertEqual(scl_pkg.collection, self.scl)
        self.assertEqual(scl_pkg.pid_v2, "S0103-65642009000300003")

    def test_without_collection_finds_unlinked_package_by_name(self):
        # sem coleção (ex.: ingresso), o pacote não é vinculado a um
        # documento na coleção
        pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name="upload")
        obj = SPSPkg._create_or_update(
            user=self.user,
            sps_pkg_name="upload",
            registered_in_core=True,
            pkg_name_list=["upload"],
            collection_pid_v2=None,
        )
        self.assertEqual(obj.id, pkg.id)
        self.assertIsNone(obj.collection)


class SPSPkgCompleteCollectionPidV2TestCase(TestCase):
    """
    Pacote anterior à separação por coleção (ppx, pid_v3, pid_v2 sem
    collection_pid_v2) é vinculado ao documento na coleção pela migração ou
    pela tarefa em lotes, somente se não houver ambiguidade
    """

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="completeuser", password="pass"
        )
        self.scl = Collection.objects.create(creator=self.user, acron="scl")
        self.psi = Collection.objects.create(creator=self.user, acron="psi")
        self.ppx = PidProviderXML.objects.create(creator=self.user, v3="v3-legacy")

    def legacy(self, sps_pkg_name="legacy", ppx=True, pid_v2="S0103-65642009000300003"):
        return SPSPkg.objects.create(
            creator=self.user,
            sps_pkg_name=sps_pkg_name,
            ppx=self.ppx if ppx else None,
            pid_v3=self.ppx.v3,
            pid_v2=pid_v2,
        )

    def test_links_package_of_a_single_collection(self):
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg, pid=pkg.pid_v2)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "linked")

        pkg.refresh_from_db()
        self.assertEqual(pkg.collection, self.scl)
        self.assertEqual(pkg.collection_pid_v2.pid_provider_xml, self.ppx)
        self.assertEqual(pkg.collection_pid_v2.pid_v2, "S0103-65642009000300003")
        self.assertEqual(pkg.collection_pid_v2.sps_pkg_name, "legacy")
        self.assertEqual(pkg.ppx, self.ppx)
        self.assertEqual(pkg.pid_v3, "v3-legacy")

    def test_links_to_the_existing_document_in_the_collection(self):
        existing = make_collection_pid_v2(
            self.user, "scl", ppx=self.ppx, pid_v2="S0103-65642009000300003"
        )
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        pkg.complete_collection_pid_v2(self.user)

        self.assertEqual(pkg.collection_pid_v2, existing)

    def test_link_keeps_the_legacy_fields(self):
        existing = make_collection_pid_v2(
            self.user, "scl", ppx=self.ppx, pid_v2="S0103-65642009000399999"
        )
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "linked")

        pkg.refresh_from_db()
        self.assertEqual(pkg.collection_pid_v2, existing)
        # campo legado mantido; o dado do documento na coleção é preferido
        self.assertEqual(pkg.pid_v2, "S0103-65642009000300003")
        self.assertEqual(pkg.get_pid_v2(), "S0103-65642009000399999")
        self.assertEqual(pkg.get_ppx_id(), self.ppx.id)

    def test_link_completes_the_empty_legacy_fields(self):
        pkg = self.legacy(ppx=False, pid_v2=None)
        make_article_proc(self.user, self.scl, sps_pkg=pkg, pid="S0103-65642009000300003")

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "linked")

        pkg.refresh_from_db()
        # ppx: o único do pid_v3; pid_v2: o do ArticleProc
        self.assertEqual(pkg.ppx, self.ppx)
        self.assertEqual(pkg.pid_v2, "S0103-65642009000300003")

    def test_link_with_sync_fields_updates_the_legacy_fields(self):
        make_collection_pid_v2(
            self.user, "scl", ppx=self.ppx, pid_v2="S0103-65642009000399999"
        )
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        pkg.complete_collection_pid_v2(self.user, sync_fields=True)

        pkg.refresh_from_db()
        self.assertEqual(pkg.pid_v2, "S0103-65642009000399999")

    def test_finds_ppx_by_pid_v3(self):
        pkg = self.legacy(ppx=False)
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "linked")
        pkg.refresh_from_db()
        self.assertEqual(pkg.ppx, self.ppx)

    def test_does_not_link_package_of_more_than_one_collection(self):
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)
        make_article_proc(self.user, self.psi, sps_pkg=pkg)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "no_collection")
        pkg.refresh_from_db()
        self.assertIsNone(pkg.collection_pid_v2)
        self.assertEqual(CollectionPidV2.objects.count(), 0)

    def test_does_not_link_when_the_two_latest_article_procs_are_of_one_collection(self):
        # ArticleProc.Meta.ordering (-updated) não pode entrar no DISTINCT:
        # com ele, os 2 primeiros valores seriam da mesma coleção
        pkg = self.legacy()
        make_article_proc(self.user, self.psi, sps_pkg=pkg)
        make_article_proc(self.user, self.scl, sps_pkg=pkg)
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        self.assertIsNone(pkg.get_article_proc_of_unique_collection())
        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "no_collection")

    def test_exclude_invalid_records_keeps_ambiguous_packages_of_the_same_ppx(self):
        pid_v2 = "S0103-65642009000300003"
        older = self.legacy("legacy-a", pid_v2=pid_v2)
        newer = self.legacy("legacy-b", pid_v2=pid_v2)
        # coleção ambígua: os dois continuam sem vínculo
        make_article_proc(self.user, self.scl, pid=pid_v2)
        make_article_proc(self.user, self.psi, pid=pid_v2)

        result = SPSPkg._exclude_invalid_records(
            self.user,
            "0103-656420090003",
            delete_sps_pkg_which_ppx_is_missing=True,
            delete_sps_pkg_which_is_duplicated=True,
        )

        self.assertEqual(result["exceptions"], [])
        self.assertEqual(result["total_deleted_items"], 0)
        self.assertEqual(
            set(SPSPkg.objects.values_list("id", flat=True)), {older.id, newer.id}
        )

    def test_does_not_link_package_without_ppx(self):
        pkg = self.legacy(ppx=False)
        pkg.pid_v3 = None
        pkg.save()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "no_ppx")

    def test_does_not_link_when_the_document_in_the_collection_has_package(self):
        linked = make_sps_pkg(
            creator=self.user,
            sps_pkg_name="linked",
            collection_pid_v2=make_collection_pid_v2(self.user, "scl", ppx=self.ppx),
        )
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)

        self.assertEqual(pkg.complete_collection_pid_v2(self.user), "taken")
        pkg.refresh_from_db()
        self.assertIsNone(pkg.collection_pid_v2)
        linked.refresh_from_db()
        self.assertIsNotNone(linked.collection_pid_v2)

    def test_get_links_and_returns_package_of_the_collection(self):
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)
        collection_pid_v2 = make_collection_pid_v2(self.user, "scl", ppx=self.ppx)

        self.assertEqual(SPSPkg.get(collection_pid_v2, self.user), pkg)
        pkg.refresh_from_db()
        self.assertEqual(pkg.collection_pid_v2, collection_pid_v2)

    def test_get_does_not_return_package_of_another_collection(self):
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)
        psi_collection_pid_v2 = make_collection_pid_v2(self.user, "psi", ppx=self.ppx)

        with self.assertRaises(SPSPkg.DoesNotExist):
            SPSPkg.get(psi_collection_pid_v2, self.user)
        # completado para a sua coleção
        pkg.refresh_from_db()
        self.assertEqual(pkg.collection, self.scl)

    def test_create_or_update_creates_package_for_another_collection(self):
        pkg = self.legacy()
        make_article_proc(self.user, self.scl, sps_pkg=pkg)
        psi_collection_pid_v2 = make_collection_pid_v2(
            self.user, "psi", ppx=self.ppx, pid_v2="S1678-51772009000300003"
        )

        obj = SPSPkg._create_or_update(
            user=self.user,
            sps_pkg_name="legacy",
            registered_in_core=True,
            pkg_name_list=["legacy"],
            collection_pid_v2=psi_collection_pid_v2,
            current_sps_pkg=None,
            ppx_id=self.ppx.id,
            pid_v3=self.ppx.v3,
            pid_v2="S1678-51772009000300003",
        )

        self.assertNotEqual(obj.id, pkg.id)
        self.assertEqual(obj.collection, self.psi)
        self.assertEqual(obj.pid_v2, "S1678-51772009000300003")
        pkg.refresh_from_db()
        self.assertEqual(pkg.collection, self.scl)
        self.assertEqual(pkg.pid_v2, "S0103-65642009000300003")

    def test_batch_advances_the_cursor_over_ambiguous_packages(self):
        ambiguous = self.legacy("ambiguous")
        make_article_proc(self.user, self.scl, sps_pkg=ambiguous)
        make_article_proc(self.user, self.psi, sps_pkg=ambiguous)
        other_ppx = PidProviderXML.objects.create(creator=self.user, v3="v3-other")
        linkable = SPSPkg.objects.create(
            creator=self.user, sps_pkg_name="linkable", ppx=other_ppx
        )
        make_article_proc(self.user, self.scl, sps_pkg=linkable)

        stats, last_id, done = SPSPkg.complete_collection_pid_v2_batch(
            self.user, last_id=0, batch_size=1
        )
        self.assertEqual(stats, {"no_collection": 1})
        self.assertEqual(last_id, ambiguous.id)
        self.assertFalse(done)

        stats, last_id, done = SPSPkg.complete_collection_pid_v2_batch(
            self.user, last_id=last_id, batch_size=1
        )
        self.assertEqual(stats, {"linked": 1})
        self.assertEqual(last_id, linkable.id)

        stats, last_id, done = SPSPkg.complete_collection_pid_v2_batch(
            self.user, last_id=last_id, batch_size=1
        )
        self.assertEqual(stats, {})
        self.assertTrue(done)
