from datetime import timedelta
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from collection.models import Collection
from pid_provider import unused_xml_versions
from pid_provider.models import CollectionPidV2, PidProviderXML, XMLVersion


class DeleteUnusedXMLVersionsTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)

        self.user = get_user_model().objects.create(username="u")
        self.ppx = PidProviderXML.objects.create(
            creator=self.user, v3="V3", pkg_name="0034-8910-rsp-38-02-24"
        )

    def create_version(self, days=30):
        item = XMLVersion(creator=self.user, pid_provider_xml=self.ppx)
        item.save_file("V3.xml", b"<article/>")
        item.save()
        XMLVersion.objects.filter(pk=item.pk).update(
            created=timezone.now() - timedelta(days=days)
        )
        return item

    def call(self, *args):
        out = StringIO()
        call_command("delete_unused_xml_versions", *args, stdout=out)
        return out.getvalue()

    def file_exists(self, item):
        return item.file.storage.exists(item.file.name)

    def test_only_reports_by_default(self):
        item = self.create_version()

        self.assertIn("a apagar: 1", self.call())
        self.assertTrue(XMLVersion.objects.filter(pk=item.pk).exists())
        self.assertTrue(self.file_exists(item))

    def test_deletes_only_unused_versions(self):
        unused = self.create_version()
        in_document = self.create_version()
        in_collection = self.create_version()
        PidProviderXML.objects.filter(pk=self.ppx.pk).update(
            current_version=in_document
        )
        CollectionPidV2.objects.create(
            creator=self.user,
            pid_provider_xml=self.ppx,
            collection=Collection.objects.create(acron="scl", creator=self.user),
            pid_v2="V2",
            current_version=in_collection,
        )

        self.assertIn("apagadas: 1", self.call("--delete"))

        self.assertEqual(
            {in_document.pk, in_collection.pk},
            set(XMLVersion.objects.values_list("pk", flat=True)),
        )
        self.assertFalse(self.file_exists(unused))
        self.assertTrue(self.file_exists(in_document))
        self.assertTrue(self.file_exists(in_collection))
        self.assertIn("apagadas: 0", self.call("--delete"))

    def test_keeps_recent_versions(self):
        item = self.create_version(days=1)

        self.assertIn("apagadas: 0", self.call("--delete"))
        self.assertTrue(self.file_exists(item))
        self.assertIn("apagadas: 1", self.call("--delete", "--min-days", "0"))

    def test_keeps_version_that_became_used_after_the_selection(self):
        item = self.create_version()
        PidProviderXML.objects.filter(pk=self.ppx.pk).update(current_version=item)

        self.assertIsNone(unused_xml_versions.delete_xml_version(item.pk))
        self.assertTrue(self.file_exists(item))

    def test_keeps_file_shared_with_other_version(self):
        unused = self.create_version()
        used = self.create_version()
        XMLVersion.objects.filter(pk=used.pk).update(file=unused.file.name)
        PidProviderXML.objects.filter(pk=self.ppx.pk).update(current_version=used)

        self.assertIn("apagadas: 1", self.call("--delete"))
        self.assertTrue(self.file_exists(unused))

    def test_missing_file(self):
        item = self.create_version()
        item.file.storage.delete(item.file.name)

        self.assertIn("apagadas: 1", self.call("--delete"))

    def test_continues_if_the_file_cannot_be_deleted(self):
        self.create_version()
        self.create_version()

        with patch(
            "django.core.files.storage.FileSystemStorage.delete",
            side_effect=PermissionError,
        ), patch.object(unused_xml_versions.logging, "exception") as log:
            self.assertIn("apagadas: 2", self.call("--delete"))

        self.assertEqual(2, log.call_count)
