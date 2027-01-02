import os
from io import BytesIO, StringIO
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from django.core.management import call_command
from django.urls import reverse
from PIL import Image

from files_storage.models import AssetFile
from upload.models import Package
from upload.package_files import optimise_package_files, render_package_html
from upload.utils.file_utils import delete_file

XML = b"""<article xmlns:xlink="http://www.w3.org/1999/xlink" xml:lang="pt"
 article-type="research-article" dtd-version="1.1" specific-use="sps-1.9">
<front><article-meta><title-group><article-title>%s</article-title></title-group>
</article-meta></front>
<body><sec><title>S</title><fig id="f1"><label>Figura 1</label>
<graphic xlink:href="a01-gf01.tif"/></fig></sec></body></article>"""


def make_zip(title=b"Primeiro"):
    image = BytesIO()
    Image.new("RGB", (300, 200), "red").save(image, "TIFF")
    content = BytesIO()
    with ZipFile(content, "w") as zf:
        zf.writestr("a01.xml", XML % title)
        zf.writestr("a01-gf01.tif", image.getvalue())
        zf.writestr("a01.pdf", b"%PDF")
    return content.getvalue()


@pytest.fixture
def user(db, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return django_user_model.objects.create_superuser(
        username="u", email="u@example.org", password="p"
    )


@pytest.fixture
def package(user):
    return Package.create(user, "a01", None, "a01.zip", make_zip())


def optimise(package):
    """Como task_receive_package: o zip é apagado depois de usado"""
    delete_file(optimise_package_files(package))


def find(root, suffix):
    return [
        os.path.join(folder, name)
        for folder, dirs, names in os.walk(root)
        for name in dirs + names
        if name.endswith(suffix)
    ]


def test_preview_uses_the_optimised_image(user, package, settings, client):
    optimise(package)

    image = package.preview_items.get(name="a01-gf01.png")
    client.force_login(user)
    response = client.get(
        reverse("upload:preview_document"),
        {"package_id": package.pk, "xml_path": "a01.xml", "language": "pt"},
    )

    html = response.content.decode()
    assert "Primeiro" in html
    assert image.asset_file.file.url in html
    assert find(settings.MEDIA_ROOT, ".optz") == []
    assert find(settings.MEDIA_ROOT, ".optz.zip") == []


def test_update_replaces_the_preview(package, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        optimise(package)
        total = AssetFile.objects.count()

    with django_capture_on_commit_callbacks(execute=True):
        package.save_file("a01.zip", make_zip(b"Segundo"))
    assert package.preview_items.count() == 0
    assert "Segundo" in render_package_html(package, "a01.xml", "pt")

    with django_capture_on_commit_callbacks(execute=True):
        optimise(package)
    assert "Segundo" in render_package_html(package, "a01.xml", "pt")
    assert AssetFile.objects.count() == total


def test_repeating_the_optimisation_does_not_repeat_files(
    package, django_capture_on_commit_callbacks
):
    optimise(package)
    names = set(AssetFile.objects.values_list("file", flat=True))

    with django_capture_on_commit_callbacks(execute=True):
        optimise(package)

    assert set(AssetFile.objects.values_list("file", flat=True)) == names
    for item in package.preview_items.all():
        assert os.path.isfile(item.asset_file.file.path)


@pytest.fixture
def old_folder(package):
    """Pasta .optz e o respectivo zip, como nas versões anteriores"""
    folder = package.file.path.replace(".zip", ".optz")
    with ZipFile(BytesIO(make_zip(b"Otimizado"))) as zf:
        zf.extractall(folder)
    with open(f"{folder}.zip", "wb") as fp:
        fp.write(b"zip")
    return folder


def test_preview_of_previous_versions_still_works(package, old_folder):
    html = render_package_html(package, "a01.xml", "pt")

    assert "Otimizado" in html
    assert ".optz/a01-gf01" in html


def call(*args):
    out = StringIO()
    call_command("move_preview_folders", *args, stdout=out)
    return out.getvalue()


def test_command_moves_folders(package, old_folder):
    other = os.path.join(os.path.dirname(old_folder), "old.optz")
    os.mkdir(other)

    assert "mover: 2" in call()
    assert os.path.isdir(old_folder)

    out = call("--move")

    assert "movidas: 1. Apagadas, sem pacote: 1" in out
    assert not os.path.exists(old_folder)
    assert not os.path.exists(f"{old_folder}.zip")
    assert not os.path.exists(other)
    html = render_package_html(package, "a01.xml", "pt")
    assert "Otimizado" in html
    assert "/assets/" in html
    assert "mover: 0" in call()


def test_command_keeps_the_folder_if_it_fails(package, old_folder):
    with patch.object(AssetFile, "get_or_create", side_effect=OSError("disk full")):
        assert "mantidas: 1" in call("--move")

    assert os.path.isdir(old_folder)
    assert package.preview_items.count() == 0
