import shutil
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from scielo_classic_website.models.issue_folder import fix_html_content

from collection.models import Collection
from migration.models import MigratedFile

TEXT = "<p>Tradução: a formação da criança</p>"


class MigratedFileTextTest(SimpleTestCase):
    """
    O texto lido tem que ser o do arquivo original (bases/translation), que
    pode estar em UTF-8 ou ISO-8859-1
    """

    def setUp(self):
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)
        settings = override_settings(MEDIA_ROOT=media_root)
        settings.enable()
        self.addCleanup(settings.disable)

    def get_migrated_file(self, content, component_type="html"):
        migrated_file = MigratedFile(
            collection=Collection(acron="psi"),
            original_path="bases/translation/psicousp/v20n3/en_a07.htm",
            component_type=component_type,
        )
        with patch.object(MigratedFile, "save"):
            migrated_file.save_file("en_a07.htm", content)
        return migrated_file

    def test_translation_converted_by_scielo_migration(self):
        for encoding in ("utf-8", "iso-8859-1"):
            with self.subTest(encoding=encoding):
                content = fix_html_content(TEXT.encode(encoding))
                self.assertEqual(TEXT, self.get_migrated_file(content).text)

    def test_html_saved_as_the_original_file(self):
        for encoding in ("utf-8", "iso-8859-1"):
            with self.subTest(encoding=encoding):
                migrated_file = self.get_migrated_file(TEXT.encode(encoding))
                self.assertEqual(TEXT, migrated_file.text)

    def test_xml(self):
        migrated_file = self.get_migrated_file(TEXT.encode("utf-8"), "xml")
        self.assertEqual(TEXT, migrated_file.text)

    def test_other_types_have_no_text(self):
        self.assertIsNone(self.get_migrated_file(b"%PDF-1.4", "rendition").text)

    def test_missing_file(self):
        with self.assertLogs(level="ERROR"):
            self.assertIsNone(MigratedFile(component_type="html").text)

    def test_get_lines(self):
        migrated_file = self.get_migrated_file("pid1 pid2\npid3\n", "txt")
        self.assertEqual(["pid1", "pid2", "pid3"], migrated_file.get_lines())
