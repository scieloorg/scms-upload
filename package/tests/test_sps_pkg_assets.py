import os
from io import BytesIO, StringIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import TestCase, override_settings

from files_storage.models import AssetFile
from package.models import SPSPkg

NAME = "0034-8910-rsp-38-02-24"
PDF = b"%PDF" * 1000
JPG = b"jpg" * 1000


def make_zip(xml=b"<article/>"):
    content = BytesIO()
    with ZipFile(content, "w") as zf:
        zf.writestr(f"{NAME}.xml", xml)
        zf.writestr(f"{NAME}.pdf", PDF)
        zf.writestr(f"{NAME}-gf01.jpg", JPG)
    return content.getvalue()


def read_zip(path):
    with ZipFile(path) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


class SPSPkgAssetsTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)
        self.user = get_user_model().objects.create(username="u")

    def create(self, content=None):
        sps_pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name=NAME)
        sps_pkg.save_file(f"{NAME}.zip", content or make_zip())
        return sps_pkg

    def create_legacy(self):
        sps_pkg = SPSPkg.objects.create(creator=self.user, sps_pkg_name=NAME)
        sps_pkg.file.save(f"{NAME}.zip", ContentFile(make_zip()))
        return sps_pkg

    def assert_full_package(self, sps_pkg, xml=b"<article/>"):
        with sps_pkg.full_zip_path() as path:
            self.assertEqual(
                {
                    f"{NAME}.xml": xml,
                    f"{NAME}.pdf": PDF,
                    f"{NAME}-gf01.jpg": JPG,
                },
                read_zip(path),
            )

    def test_collections_share_pdfs_and_images(self):
        scl = self.create(make_zip(b"<scl/>"))
        psi = self.create(make_zip(b"<psi/>"))

        self.assertEqual({f"{NAME}.xml": b"<scl/>"}, read_zip(scl.file.path))
        self.assertEqual(2, AssetFile.objects.count())
        self.assert_full_package(scl, b"<scl/>")
        self.assert_full_package(psi, b"<psi/>")

    def test_update_keeps_the_package_of_the_other_collection(self):
        scl = self.create(make_zip(b"<scl/>"))
        psi = self.create(make_zip(b"<psi/>"))

        with self.captureOnCommitCallbacks(execute=True):
            psi.save_file(f"{NAME}.zip", make_zip(b"<new/>"))

        self.assert_full_package(SPSPkg.objects.get(pk=scl.pk), b"<scl/>")
        self.assert_full_package(SPSPkg.objects.get(pk=psi.pk), b"<new/>")
        self.assertEqual(2, len(os.listdir(os.path.dirname(psi.file.path))))

    def test_publication_uses_the_full_package(self):
        for sps_pkg in (self.create(), self.create_legacy()):
            with self.subTest(items=sps_pkg.asset_items.count()):
                with patch.object(SPSPkg, "upload_to_the_cloud") as upload:
                    upload.return_value = {"uri": "https://minio/x"}
                    # sem otimização: envia os arquivos do pacote completo
                    with patch(
                        "package.models.SPPackage.from_file", side_effect=ValueError
                    ), patch("package.models.get_xml_with_pre"):
                        sps_pkg.upload_zip_content_to_the_cloud(self.user, None, {})

                sent = {call.args[2] for call in upload.call_args_list if call.args}
                sent |= {
                    call.kwargs.get("filename") for call in upload.call_args_list
                }
                self.assertLessEqual({f"{NAME}.pdf", f"{NAME}-gf01.jpg"}, sent)

    def test_command_separates_assets(self):
        items = [self.create_legacy(), self.create_legacy()]
        out = StringIO()

        with self.captureOnCommitCallbacks(execute=True):
            call_command("separate_sps_pkg_assets", "--apply", stdout=out)

        self.assertIn("convertidos: 2", out.getvalue())
        self.assertEqual(2, AssetFile.objects.count())
        for item in items:
            item = SPSPkg.objects.get(pk=item.pk)
            self.assertEqual([f"{NAME}.xml"], list(read_zip(item.file.path)))
            self.assert_full_package(item)
