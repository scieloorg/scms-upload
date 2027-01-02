import os
from io import BytesIO, StringIO
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command

from upload.models import Package, PackageZip
from upload.submitted_files import delete_submitted_file
from upload.tasks import task_receive_packages

FILES = {
    "pkg/a01.xml": b"<article/>",
    "pkg/a01.pdf": b"%PDF a01",
    "pkg/a01-gf01.jpg": b"jpg a01",
    "pkg/b02.xml": b"<article/>",
    "pkg/b02.pdf": b"%PDF b02",
}


@pytest.fixture
def user(db, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return django_user_model.objects.create(username="u")


def submit(user, files=FILES, content=None):
    if content is None:
        buffer = BytesIO()
        with ZipFile(buffer, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        content = buffer.getvalue()
    pkg_zip = PackageZip(creator=user, name="batch")
    pkg_zip.file.save("batch.zip", ContentFile(content))
    return pkg_zip


@pytest.fixture
def receive(user, django_capture_on_commit_callbacks):
    return Receiver(user, django_capture_on_commit_callbacks)


class Receiver:
    def __init__(self, user, capture):
        self.user = user
        self.capture = capture

    def __call__(self, pkg_zip):
        with patch("upload.tasks.prepare_package_reception"):
            with self.capture(execute=True):
                task_receive_packages.run(self.user.pk, pkg_zip.pk)
        pkg_zip.refresh_from_db()


def test_file_is_deleted_after_reception(user, receive):
    pkg_zip = submit(user)
    path = pkg_zip.file.path

    receive(pkg_zip)

    assert not pkg_zip.file
    assert not os.path.exists(path)
    assert str(pkg_zip) == "batch"
    found = {}
    for package in pkg_zip.packages.all():
        with package.full_zip_path() as full_path, ZipFile(full_path) as zf:
            found.update({f"pkg/{name}": zf.read(name) for name in zf.namelist()})
    assert found == FILES


@pytest.mark.parametrize(
    "extra", [{"other.pdf": b"without xml"}, {"c03.PNG": b"without xml"}]
)
def test_file_is_kept_if_something_is_not_in_the_documents(user, receive, extra):
    pkg_zip = submit(user, {**FILES, **extra})

    receive(pkg_zip)

    assert pkg_zip.packages.count() == 2
    assert os.path.isfile(pkg_zip.file.path)


def test_hidden_files_and_folders_do_not_matter(user, receive):
    pkg_zip = submit(user, {**FILES, "pkg/.DS_Store": b"x", "pkg/": b""})

    receive(pkg_zip)

    assert not pkg_zip.file


def test_file_is_kept_if_the_document_has_the_full_zip(user):
    """Documento anterior à separação dos PDFs e imagens"""
    pkg_zip = submit(user)
    package = Package.objects.create(creator=user, name="a01", pkg_zip=pkg_zip)
    with open(pkg_zip.file.path, "rb") as fp:
        package.file.save("a01.zip", ContentFile(fp.read()))

    assert delete_submitted_file(pkg_zip) is None
    assert os.path.isfile(pkg_zip.file.path)


def test_command(user, receive, django_capture_on_commit_callbacks):
    pkg_zip = submit(user)
    with patch("upload.tasks.delete_submitted_file"):
        receive(pkg_zip)
    invalid = submit(user, content=b"not a zip")
    Package.objects.create(creator=user, name="c03", pkg_zip=invalid)
    path = pkg_zip.file.path

    out = StringIO()
    call_command("delete_submitted_files", stdout=out)
    assert "verificar: 2" in out.getvalue()
    assert os.path.isfile(path)

    with django_capture_on_commit_callbacks(execute=True):
        call_command("delete_submitted_files", "--delete", stdout=out)

    assert "apagados: 1" in out.getvalue()
    assert "documentos: 1" in out.getvalue()
    assert not os.path.exists(path)
    assert os.path.isfile(invalid.file.path)
