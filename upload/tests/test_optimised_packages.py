import os
from io import StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.core.exceptions import SuspiciousFileOperation
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from upload import tasks
from upload.optimised_packages import delete_optimised_zip_files
from upload.utils import file_utils, package_utils

PKG_DIR = "upload/0034/8910/zip"


class MediaTestCase(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        media = override_settings(MEDIA_ROOT=self.root)
        media.enable()
        self.addCleanup(media.disable)

    def create_zip(self, name, content=b"<article/>"):
        path = os.path.join(self.root, PKG_DIR, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with ZipFile(path, "w") as zf:
            zf.writestr("a.xml", content)
        return path


class DeleteOptimisedZipFilesTest(MediaTestCase):
    def setUp(self):
        super().setUp()
        self.package = self.create_zip("a.zip")
        self.optimised = self.create_zip("a.optz.zip")
        file_utils.unzip(self.optimised)
        # sem a pasta descompactada
        self.without_folder = self.create_zip("b.optz.zip")

    def test_only_reports_by_default(self):
        out = StringIO()
        call_command("delete_optimised_zip_files", stdout=out)

        self.assertIn("a apagar: 1", out.getvalue())
        self.assertTrue(os.path.exists(self.optimised))

    def test_deletes_only_the_repeated_zip(self):
        out = StringIO()
        call_command("delete_optimised_zip_files", "--delete", stdout=out)

        self.assertIn("apagados: 1", out.getvalue())
        self.assertFalse(os.path.exists(self.optimised))
        self.assertTrue(os.path.exists(self.package))
        self.assertTrue(os.path.exists(self.without_folder))
        self.assertTrue(
            os.path.exists(os.path.join(self.root, PKG_DIR, "a.optz", "a.xml"))
        )

    def test_can_be_executed_again(self):
        delete_optimised_zip_files(self.root, delete=True)
        self.assertEqual(
            {"total": 0, "size": 0}, delete_optimised_zip_files(self.root, delete=True)
        )


class PreviewWithoutOptimisedZipTest(MediaTestCase):
    def setUp(self):
        super().setUp()
        self.create_zip("a.zip", b"<original/>")
        self.name = f"{PKG_DIR}/a.zip"

    def create_optimised_folder(self):
        path = self.create_zip("a.optz.zip", b"<optimised/>")
        file_utils.unzip(path)
        os.unlink(path)

    def get_rendered_source(self, xml_path="a.xml"):
        with (
            patch.object(
                package_utils, "get_xml_strio_for_preview"
            ) as mock_get_source,
            patch.object(package_utils, "HTMLGenerator"),
            patch.object(package_utils.etree, "tostring"),
        ):
            package_utils.render_html(self.name, xml_path, "pt")
        return mock_get_source.call_args.args

    def test_uses_the_folder(self):
        self.create_optimised_folder()

        content, url = self.get_rendered_source()

        self.assertEqual(b"<optimised/>", content)
        self.assertEqual(f"/media/{PKG_DIR}/a.optz", url)

    def test_uses_the_package_if_it_was_not_optimised(self):
        content, _url = self.get_rendered_source()

        self.assertEqual(b"<original/>", content)

    def test_uses_the_package_if_xml_path_is_not_given(self):
        self.create_optimised_folder()

        content, _url = self.get_rendered_source(xml_path=None)

        self.assertEqual(b"<original/>", content)

    def test_xml_path_cannot_leave_the_package_folder(self):
        self.create_optimised_folder()

        with self.assertRaises(SuspiciousFileOperation):
            file_utils.get_optimised_xml_content(self.name, "../a.zip")


class OptimisePackageTest(MediaTestCase):
    def test_creates_the_folder_used_by_the_preview(self):
        path = self.create_zip("a.zip")

        with patch.object(
            package_utils,
            "optimise_package",
            side_effect=self.copy_package,
        ):
            target = tasks.task_optimise_package(path)
        file_utils.delete_file(target)

        self.assertFalse(os.path.exists(target))
        self.assertEqual(
            b"<article/>",
            file_utils.get_optimised_xml_content(f"{PKG_DIR}/a.zip", "a.xml"),
        )

    @staticmethod
    def copy_package(source, target):
        with open(source, "rb") as fp, open(target, "wb") as out:
            out.write(fp.read())
