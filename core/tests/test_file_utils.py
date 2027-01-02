import os
from tempfile import TemporaryDirectory

from django.test import SimpleTestCase

from core.utils.file_utils import delete_files


class DeleteFilesTest(SimpleTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def create(self, name):
        path = os.path.join(self.dir, name)
        with open(path, "w") as fp:
            fp.write(name)
        return path

    def test_deletes_only_the_given_file(self):
        """
        O sufixo acrescentado pelo storage do Django indica arquivo de outro
        registro com o mesmo nome, que não pode ser apagado junto
        """
        name = "0034-8910-rsp-38-02-24"
        others = [
            self.create(f"{name}.zip"),
            self.create(f"{name}_Xyz1234.zip"),
            self.create(f"{name}0.zip"),
        ]
        path = self.create(f"{name}_Ba7KXdi.zip")

        delete_files(path)

        self.assertFalse(os.path.exists(path))
        for other in others:
            self.assertTrue(os.path.exists(other), other)

    def test_underscore_in_original_name(self):
        other = self.create("a02.xml")
        path = self.create("a_01.xml")

        delete_files(path)

        self.assertFalse(os.path.exists(path))
        self.assertTrue(os.path.exists(other))

    def test_missing_file_does_not_raise(self):
        other = self.create("a.zip")

        delete_files(os.path.join(self.dir, "a_Ba7KXdi.zip"))

        self.assertTrue(os.path.exists(other))

    def test_empty_path_does_not_raise(self):
        delete_files(None)
        delete_files("")
