import json
import os
from io import StringIO
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase, override_settings

from collection.models import Collection
from files_storage.minio import MinioStorage
from files_storage.models import MinioConfiguration
from files_storage.private_media import (
    PrivateMediaStorage,
    PrivateStorageError,
    get_private_minio,
    is_public_policy,
    local_file_path,
)
from migration.models import MigratedFile


class FakeMinio:
    bucket = "private"

    def __init__(self, policy=None):
        self.objects = {}
        self.policy = policy

    def get_or_create_bucket_policy(self):
        return self.policy

    def stat(self, name):
        if name in self.objects:
            return SimpleNamespace(size=len(self.objects[name]))

    def fput(self, path, name, mimetype=None):
        with open(path, "rb") as fp:
            self.objects[name] = fp.read()

    def fget(self, name, path):
        with open(path, "wb") as fp:
            fp.write(self.objects[name])

    def read_into(self, name, fp):
        fp.write(self.objects[name])

    def delete(self, name):
        self.objects.pop(name, None)

    def get_temporary_url(self, name, expires):
        return f"https://minio/{name}?signature"


class FakeMinioFailsOnce(FakeMinio):
    failed = False

    def fput(self, path, name, mimetype=None):
        if not self.failed:
            self.failed = True
            raise OSError("unavailable")
        super().fput(path, name, mimetype)


PUBLIC_POLICY = json.dumps(
    MinioStorage("h", "a", "s", "b", "", "", None).POLICY_READ_ONLY
)


class MediaMixin:
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)
        self.root = tmp.name

    def use_minio(self, minio, storage):
        patcher = patch.object(storage, "get_minio", return_value=minio)
        patcher.start()
        self.addCleanup(patcher.stop)
        storage._checked_bucket = None
        return minio


class PrivateMediaStorageTest(MediaMixin, SimpleTestCase):
    def setUp(self):
        super().setUp()
        self.storage = PrivateMediaStorage("migration")

    def test_uses_disk_if_there_is_no_configuration(self):
        self.use_minio(None, self.storage)

        name = self.storage.save("a/b.txt", ContentFile(b"abc"))

        self.assertTrue(os.path.isfile(os.path.join(self.root, name)))
        self.assertEqual("/media/a/b.txt", self.storage.url(name))
        with self.storage.open(name) as fp:
            self.assertEqual(b"abc", fp.read())
        self.storage.delete(name)
        self.assertFalse(self.storage.exists(name))

    def test_uses_private_bucket(self):
        minio = self.use_minio(FakeMinio(), self.storage)

        name = self.storage.save("a/b.txt", ContentFile(b"abc"))

        self.assertEqual({"a/b.txt": b"abc"}, minio.objects)
        self.assertFalse(os.path.exists(os.path.join(self.root, name)))
        self.assertEqual(3, self.storage.size(name))
        self.assertEqual("https://minio/a/b.txt?signature", self.storage.url(name))
        with self.storage.open(name) as fp:
            self.assertEqual(b"abc", fp.read())
        self.storage.delete(name)
        self.assertEqual({}, minio.objects)

    def test_files_on_disk_remain_available(self):
        self.use_minio(None, self.storage)
        name = self.storage.save("a/b.txt", ContentFile(b"abc"))
        self.use_minio(FakeMinio(), self.storage)

        with self.storage.open(name) as fp:
            self.assertEqual(b"abc", fp.read())
        self.assertEqual("/media/a/b.txt", self.storage.url(name))
        # o nome está em uso no disco
        self.assertNotEqual(name, self.storage.save(name, ContentFile(b"x")))

    def test_refuses_public_bucket(self):
        minio = self.use_minio(FakeMinio(PUBLIC_POLICY), self.storage)

        with self.assertRaises(PrivateStorageError):
            self.storage.save("a/b.txt", ContentFile(b"abc"))

        self.assertEqual({}, minio.objects)

    def test_missing_file(self):
        self.use_minio(FakeMinio(), self.storage)

        with self.assertRaises(FileNotFoundError):
            self.storage.open("missing.txt")

    def test_disk_file_is_kept_if_the_copy_is_incomplete(self):
        self.use_minio(None, self.storage)
        name = self.storage.save("a/b.txt", ContentFile(b"abc"))
        minio = self.use_minio(FakeMinio(), self.storage)

        with patch.object(minio, "stat", return_value=SimpleNamespace(size=1)):
            with self.assertRaises(PrivateStorageError):
                self.storage.move_to_bucket(name)

        self.assertTrue(self.storage.exists_on_disk(name))


class PublicPolicyTest(SimpleTestCase):
    def test_is_public_policy(self):
        account = {"AWS": ["arn:aws:iam::1:root"]}
        for expected, principal, effect in (
            (True, "*", "Allow"),
            (True, {"AWS": "*"}, "Allow"),
            (True, {"AWS": ["*"]}, "Allow"),
            (False, {"AWS": ["*"]}, "Deny"),
            (False, account, "Allow"),
        ):
            with self.subTest(principal=principal, effect=effect):
                policy = {"Statement": [{"Effect": effect, "Principal": principal}]}
                self.assertEqual(expected, is_public_policy(json.dumps(policy)))


class GetPrivateMinioTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="u")

    def create(self, name, **kwargs):
        return MinioConfiguration.objects.create(
            creator=self.user, name=name, host="minio:9000", **kwargs
        )

    def test_does_not_use_other_configuration(self):
        self.create("website", bucket="upload")

        self.assertIsNone(get_private_minio("migration"))

    def test_does_not_set_public_policy(self):
        self.create("website", bucket="upload")
        self.create("migration", bucket="private")

        minio = get_private_minio("migration")

        self.assertEqual("private", minio.bucket)
        self.assertFalse(minio.public)

    def test_refuses_bucket_of_other_configuration(self):
        # com host_root_dir, ele é o bucket, e "bucket" é só uma pasta
        self.create("website", bucket="upload", host_root_dir="scielo")
        self.create("migration", bucket="private", host_root_dir="scielo")

        with self.assertRaises(PrivateStorageError):
            get_private_minio("migration")


class MigratedFileInPrivateBucketTest(MediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.storage = MigratedFile.file.field.storage
        self.user = get_user_model().objects.create(username="u")
        self.collection = Collection.objects.create(acron="scl", creator=self.user)

    def create(self, name="a01.htm", content="<p>ação</p>".encode("iso-8859-1")):
        return MigratedFile.create_or_update(
            user=self.user,
            collection=self.collection,
            original_path=f"bases/translation/rsp/v38n3/{name}",
            source_path=f"/classic/{name}",
            component_type="html",
            content=content,
            file_datetime_iso="2027-01-02",
        )

    def test_reads_and_updates(self):
        minio = self.use_minio(FakeMinio(), self.storage)

        item = MigratedFile.objects.get(pk=self.create().pk)

        self.assertEqual(
            ["classic_website/scl/bases/translation/rsp/v38n3/a01.htm"],
            list(minio.objects),
        )
        self.assertEqual("<p>ação</p>", item.text)
        with local_file_path(item.file) as path:
            self.assertEqual("a01.htm", os.path.basename(path))
            self.assertTrue(os.path.isfile(path))
        self.assertFalse(os.path.exists(path))

        item.save_file("a01.htm", b"new")
        self.assertEqual([b"new"], list(minio.objects.values()))

    def move(self, *args):
        out = StringIO()
        call_command("move_migrated_files_to_bucket", *args, stdout=out)
        return out.getvalue()

    def test_command_moves_files(self):
        self.use_minio(None, self.storage)
        items = [self.create("a01.htm"), self.create("a02.htm")]
        minio = self.use_minio(FakeMinio(), self.storage)

        self.assertIn("a levar: 2", self.move())
        self.assertEqual({}, minio.objects)

        self.assertIn("levados: 2", self.move("--move"))
        self.assertEqual({i.file.name for i in items}, set(minio.objects))
        for item in items:
            self.assertFalse(self.storage.exists_on_disk(item.file.name))
            self.assertEqual("<p>ação</p>", item.text)

        self.assertIn("levados: 0", self.move("--move"))

    def test_command_continues_after_failure(self):
        self.use_minio(None, self.storage)
        items = [self.create("a01.htm"), self.create("a02.htm")]
        self.use_minio(FakeMinioFailsOnce(), self.storage)
        with patch("logging.exception"):
            output = self.move("--move")

        self.assertIn("levados: 1", output)
        self.assertIn("mantidos em disco: 1", output)
        self.assertTrue(self.storage.exists_on_disk(items[0].file.name))

    def test_command_requires_configuration(self):
        self.use_minio(None, self.storage)

        with self.assertRaises(CommandError):
            self.move("--move")
