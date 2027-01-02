from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, PropertyMock, patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from collection.models import Collection
from package.models import SPSPkg
from pid_provider.models import CollectionPidV2, PidProviderXML, XMLVersion
from proc.models import ArticleProc
from tracker import choices as tracker_choices

DONE = tracker_choices.PROGRESS_STATUS_DONE
REPROC = tracker_choices.PROGRESS_STATUS_REPROC

NAME = "0034-8910-rsp-38-02-24.xml"


class ProcessedXmlTestCase(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)

        self.user = get_user_model().objects.create(username="u")
        self.collection = Collection.objects.create(acron="scl", creator=self.user)

    def create_sps_pkg(self, v3="V3", with_version=True):
        ppx = PidProviderXML.objects.create(
            creator=self.user, v3=v3, pkg_name="0034-8910-rsp-38-02-24"
        )
        version = None
        if with_version:
            version = XMLVersion(creator=self.user, pid_provider_xml=ppx)
            version.save_file(f"{v3}.xml", b"<article/>")
            version.save()
        collection_pid_v2 = CollectionPidV2.objects.create(
            creator=self.user,
            pid_provider_xml=ppx,
            collection=self.collection,
            pid_v2=v3,
            current_version=version,
        )
        sps_pkg = SPSPkg(
            creator=self.user, sps_pkg_name="pkg", registered_in_core=True
        )
        sps_pkg.set_collection_pid_v2(collection_pid_v2)
        sps_pkg.save()
        return sps_pkg

    def create_item(self, sps_pkg=None, status=DONE, name=None):
        item = ArticleProc(
            creator=self.user,
            collection=self.collection,
            sps_pkg=sps_pkg,
            sps_pkg_status=status,
            xml_status=DONE,
        )
        if name:
            item.processed_xml = name
        else:
            item.processed_xml.save(NAME, ContentFile(b"<article/>"), save=False)
        item.save()
        return item

    def exists(self, name):
        return ArticleProc.processed_xml.field.storage.exists(name)


class DeleteProcessedXmlFilesCommandTest(ProcessedXmlTestCase):
    def delete(self, *args):
        out = StringIO()
        call_command("delete_processed_xml_files", *args, stdout=out)
        return out.getvalue()

    def test_deletes_file_of_registered_xml(self):
        item = self.create_item(self.create_sps_pkg())
        name = item.processed_xml.name

        self.assertIn("a apagar: 1", self.delete())
        self.assertTrue(self.exists(name))

        self.assertIn("apagados: 1", self.delete("--delete"))
        item.refresh_from_db()
        self.assertFalse(item.processed_xml)
        self.assertFalse(self.exists(name))

        self.assertIn("apagados: 0", self.delete("--delete"))

    def test_keeps_file_if_xml_is_not_registered(self):
        missing_file = self.create_sps_pkg("V3-C")
        version = missing_file.collection_pid_v2.current_version
        version.file.storage.delete(version.file.name)
        items = [
            self.create_item(None),
            self.create_item(self.create_sps_pkg("V3-A", with_version=False)),
            self.create_item(self.create_sps_pkg("V3-B"), status=REPROC),
            self.create_item(missing_file),
        ]

        self.assertIn("apagados: 0", self.delete("--delete"))

        for item in items:
            item.refresh_from_db()
            self.assertTrue(self.exists(item.processed_xml.name))

    def test_keeps_file_used_by_other_item(self):
        item = self.create_item(self.create_sps_pkg())
        other = self.create_item(None, name=item.processed_xml.name)

        self.delete("--delete")

        item.refresh_from_db()
        self.assertFalse(item.processed_xml)
        self.assertTrue(self.exists(other.processed_xml.name))

    def test_continues_after_interruption(self):
        """O arquivo foi apagado, mas o registro não foi atualizado"""
        item = self.create_item(self.create_sps_pkg())
        item.processed_xml.storage.delete(item.processed_xml.name)

        self.delete("--delete")

        item.refresh_from_db()
        self.assertFalse(item.processed_xml)


class GenerateSpsPackageTest(ProcessedXmlTestCase):
    def generate(self, item, sps_pkg, get_xml_result=True):
        with (
            patch("proc.models.PkgZipBuilder") as builder,
            patch("proc.models.SPSPkg.create_or_update", return_value=sps_pkg),
            patch.object(ArticleProc, "start"),
            patch.object(ArticleProc, "renditions", []),
            patch.object(ArticleProc, "translations", {}),
            patch.object(
                ArticleProc, "migrated_data", new_callable=PropertyMock
            ) as migrated_data,
            patch.object(
                ArticleProc, "xml_with_pre", new_callable=PropertyMock
            ),
            patch.object(
                ArticleProc, "get_xml", return_value=get_xml_result
            ) as get_xml,
        ):
            migrated_data.return_value = MagicMock(n_paragraphs=0)
            builder.return_value.components = {}
            builder.return_value.texts = {}
            builder.return_value.replacements = {}
            result = item.generate_sps_package(self.user)
        return result, get_xml, builder

    def test_deletes_the_file_after_registration(self):
        sps_pkg = self.create_sps_pkg()
        item = self.create_item(None, status=REPROC)
        name = item.processed_xml.name

        result, get_xml, _builder = self.generate(item, sps_pkg)

        self.assertTrue(result)
        get_xml.assert_not_called()
        item.refresh_from_db()
        self.assertEqual(DONE, item.sps_pkg_status)
        self.assertFalse(item.processed_xml)
        self.assertFalse(self.exists(name))

    def test_keeps_the_file_if_not_registered_in_core(self):
        sps_pkg = self.create_sps_pkg()
        sps_pkg.registered_in_core = False
        item = self.create_item(None, status=REPROC)

        self.generate(item, sps_pkg)

        item.refresh_from_db()
        self.assertEqual(REPROC, item.sps_pkg_status)
        self.assertTrue(self.exists(item.processed_xml.name))

    def test_gets_the_xml_again_if_the_file_was_deleted(self):
        sps_pkg = self.create_sps_pkg()
        item = self.create_item(sps_pkg, status=REPROC)
        item.processed_xml.storage.delete(item.processed_xml.name)

        result, get_xml, builder = self.generate(item, sps_pkg)

        self.assertTrue(result)
        get_xml.assert_called_once_with(self.user)
        builder.assert_called_once()

    def test_stops_if_the_xml_is_not_obtained(self):
        sps_pkg = self.create_sps_pkg()
        item = self.create_item(sps_pkg, status=REPROC)
        item.processed_xml.storage.delete(item.processed_xml.name)

        result, _get_xml, builder = self.generate(item, sps_pkg, get_xml_result=False)

        self.assertFalse(result)
        builder.assert_not_called()
