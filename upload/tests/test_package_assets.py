import os
import shutil
from io import BytesIO, StringIO
from unittest.mock import patch
from zipfile import ZipFile

import pytest
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.urls import reverse

from files_storage.models import AssetFile
from upload import package_files
from upload.models import Package

FILES = {
    "a01.xml": b"<article/>",
    "a01.pdf": b"%PDF" * 1000,
    "a01-gf01.jpg": b"jpg" * 1000,
}


def make_zip(files):
    content = BytesIO()
    with ZipFile(content, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return content.getvalue()


def read_zip(path):
    with ZipFile(path) as zf:
        assert len(zf.namelist()) == len(set(zf.namelist()))
        return {name: zf.read(name) for name in zf.namelist()}


def stored_assets():
    root = AssetFile.file.field.storage.path("assets")
    return sorted(
        os.path.join(folder, name)
        for folder, _dirs, names in os.walk(root)
        for name in names
    )


@pytest.fixture
def user(db, django_user_model, settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return django_user_model.objects.create_superuser(
        username="u", email="u@example.org", password="p"
    )


def create_package(user, name="a01", files=FILES):
    return Package.create(user, name, None, f"{name}.zip", make_zip(files))


def create_legacy_package(user, name="a01", content=None):
    package = Package.objects.create(creator=user, name=name)
    package.file.save(f"{name}.zip", ContentFile(content or make_zip(FILES)))
    return package


def test_file_has_only_the_xml(user):
    package = create_package(user)

    assert read_zip(package.file.path) == {"a01.xml": b"<article/>"}
    assert set(package.files_list()["files"]) == set(FILES)
    with package.full_zip_path() as path:
        assert read_zip(path) == FILES
    assert not os.path.exists(path)


def test_same_content_is_stored_once(user):
    other_names = {
        "b02.xml": b"<article/>",
        "b02.pdf": FILES["a01.pdf"],
        "b02-gf01.jpg": FILES["a01-gf01.jpg"],
    }
    create_package(user)
    other = create_package(user, "b02", other_names)

    assert len(stored_assets()) == AssetFile.objects.count() == 2
    with other.full_zip_path() as path:
        assert read_zip(path) == other_names


def test_same_content_twice_in_the_package(user):
    files = {**FILES, "a01-gf02.jpg": FILES["a01-gf01.jpg"]}
    package = create_package(user, files=files)

    assert AssetFile.objects.count() == 2
    with package.full_zip_path() as path:
        assert read_zip(path) == files


def test_update_deletes_only_unused_files(user, django_capture_on_commit_callbacks):
    package = create_package(user)
    other = create_package(user, "b02")
    previous_path = package.file.path
    files = {"a01.xml": b"<new/>", "a01.pdf": b"new pdf"}

    with django_capture_on_commit_callbacks(execute=True):
        package.save_file("a01.zip", make_zip(files))

    with package.full_zip_path() as path:
        assert read_zip(path) == files
    with other.full_zip_path() as path:
        assert read_zip(path) == FILES
    assert not os.path.exists(previous_path)
    assert len(stored_assets()) == 3

    with django_capture_on_commit_callbacks(execute=True):
        other.save_file("b02.zip", make_zip(files))
    assert len(stored_assets()) == AssetFile.objects.count() == 1


def test_failure_keeps_the_previous_content(user, django_capture_on_commit_callbacks):
    package = create_package(user)

    with (
        django_capture_on_commit_callbacks(execute=True),
        patch.object(AssetFile, "get_or_create", side_effect=OSError("disk full")),
        pytest.raises(OSError),
    ):
        package.save_file("a01.zip", make_zip({"a01.xml": b"x", "a01.pdf": b"y"}))

    package = Package.objects.get(pk=package.pk)
    with package.full_zip_path() as path:
        assert read_zip(path) == FILES


def test_missing_asset_is_stored_again(user):
    create_package(user)
    for path in stored_assets():
        os.unlink(path)

    package = create_package(user, "b02")

    with package.full_zip_path() as path:
        assert read_zip(path) == FILES


def test_invalid_zip_is_kept_for_validation(user):
    package = Package.create(user, "a01", None, "a01.zip", b"not a zip")

    with open(package.file.path, "rb") as fp:
        assert fp.read() == b"not a zip"
    assert package.asset_items.count() == 0


def test_package_with_full_zip_still_works(user):
    package = create_legacy_package(user)

    assert set(package.files_list()["files"]) == set(FILES)
    with package.full_zip_path() as path:
        assert path == package.file.path
        assert read_zip(path) == FILES


def test_optimised_package_is_created_from_the_full_package(user):
    package = create_package(user)

    with patch.object(
        package_files.package_utils, "optimise_package", shutil.copyfile
    ):
        target = package_files.optimise_package_files(package)

    assert read_zip(target) == FILES
    os.unlink(target)
    assert {item.name for item in package.preview_items.all()} == set(FILES)
    # os PDFs e as imagens que não mudaram não são gravados de novo
    assert len(stored_assets()) == 3


def test_download_has_all_files(user, client):
    package = create_package(user)
    url = reverse("upload:download_package", args=[package.pk])

    assert client.get(url).status_code == 302
    client.force_login(user)
    response = client.get(url)

    assert 'filename="a01.zip"' in response["Content-Disposition"]
    assert read_zip(BytesIO(b"".join(response.streaming_content))) == FILES


def test_download_requires_access_to_the_package(report_scope, client):
    package = report_scope.package_1
    client.force_login(report_scope.unrelated_user)

    url = reverse("upload:download_package", args=[package.pk])

    assert client.get(url).status_code in (302, 403, 404)


def call(name, *args):
    out = StringIO()
    call_command(name, *args, stdout=out)
    return out.getvalue()


def test_command_separates_assets(user, django_capture_on_commit_callbacks):
    packages = [create_legacy_package(user), create_legacy_package(user, "b02")]
    invalid = create_legacy_package(user, "c03", b"not a zip")
    previous_path = packages[0].file.path

    assert "verificar: 3" in call("separate_package_assets")
    assert AssetFile.objects.count() == 0

    with django_capture_on_commit_callbacks(execute=True):
        assert "convertidos: 1" in call(
            "separate_package_assets", "--apply", "--limit", "1"
        )
        assert "convertidos: 1" in call("separate_package_assets", "--apply")
        assert "convertidos: 0" in call("separate_package_assets", "--apply")

    assert not os.path.exists(previous_path)
    assert len(stored_assets()) == 2
    for package in packages:
        package = Package.objects.get(pk=package.pk)
        assert read_zip(package.file.path) == {"a01.xml": b"<article/>"}
        with package.full_zip_path() as path:
            assert read_zip(path) == FILES
    invalid.refresh_from_db()
    assert os.path.isfile(invalid.file.path)


def test_command_keeps_the_zip_if_the_stored_content_is_wrong(
    user, django_capture_on_commit_callbacks
):
    create_package(user)
    with open(stored_assets()[0], "wb") as fp:
        fp.write(b"damaged")
    package = create_legacy_package(user, "b02")

    with django_capture_on_commit_callbacks(execute=True):
        out = call("separate_package_assets", "--apply")

    assert "mantidos como estavam: 1" in out
    package = Package.objects.get(pk=package.pk)
    assert read_zip(package.file.path) == FILES


def test_command_deletes_unused_files(user):
    package = create_package(user)

    assert "apagados: 0" in call("delete_unused_asset_files", "--delete")
    package.delete()
    assert "a apagar: 2" in call("delete_unused_asset_files")
    assert "apagados: 2" in call("delete_unused_asset_files", "--delete")
    assert stored_assets() == []
