"""
Traduções em HTML do site clássico: cada idioma pode ter dois arquivos, um com o
texto antes das referências (en_20650.htm) e outro com o texto após as
referências (en_b20650.htm).
"""

import os
import shutil
import tempfile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from lxml import etree
from scielo_classic_website.models.document import Document
from scielo_classic_website.models.issue_folder import fix_html_content

from collection.models import Collection
from migration.models import MigratedFile
from proc.models import ArticleProc, IssueProc, JournalProc

FIXTURES_PATH = os.path.join(
    "migration", "fixtures", "classic_website", "bases", "translation", "rsp", "v38n3"
)
PKG_NAME = "20650"
BEFORE = "before references"
AFTER = "after references"
BODY_TEXT = "The neural network underestimated excess mortality"
CORRESPONDENCE_TEXT = "Correspondence to"


def read_fixture(name):
    with open(os.path.join(FIXTURES_PATH, name), "rb") as fp:
        return fix_html_content(fp.read())


class ArticleTranslationsTest(TestCase):
    def setUp(self):
        media_root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media_root)
        settings = override_settings(MEDIA_ROOT=media_root)
        settings.enable()
        self.addCleanup(settings.disable)

        self.user = get_user_model().objects.create_user(username="tester")
        self.collection = Collection.get_or_create(
            acron="scl", name="SciELO Brasil", user=self.user
        )
        journal_proc = JournalProc.objects.create(
            collection=self.collection, pid="0034-8910", acron="rsp", creator=self.user
        )
        self.issue_proc = IssueProc.objects.create(
            collection=self.collection,
            pid="0034-891020040003",
            journal_proc=journal_proc,
            issue_folder="v38n3",
            creator=self.user,
        )
        self.article_proc = ArticleProc.objects.create(
            collection=self.collection,
            pid="S0034-89102004000300003",
            issue_proc=self.issue_proc,
            pkg_name=PKG_NAME,
            creator=self.user,
        )

    def add_file(self, name, part, content, lang="en"):
        migrated_file = MigratedFile.create_or_update(
            user=self.user,
            collection=self.collection,
            original_path=f"bases/translation/rsp/v38n3/{name}",
            component_type="html",
            lang=lang,
            part=part,
            pkg_name=PKG_NAME,
            content=content,
            file_datetime_iso="2026-01-01T00:00:00",
            basename=name,
        )
        self.issue_proc.issue_files.add(migrated_file)

    def add_before(self):
        self.add_file("en_20650.htm", "1", read_fixture("en_20650.htm"))

    def add_after(self):
        self.add_file("en_b20650.htm", "2", read_fixture("en_b20650.htm"))

    def assert_has_both_parts(self):
        parts = self.article_proc.translations["en"]
        self.assertEqual({BEFORE, AFTER}, set(parts))
        self.assertIn(BODY_TEXT, " ".join(parts[BEFORE].split()))
        self.assertIn(CORRESPONDENCE_TEXT, parts[AFTER])

    def test_after_references_is_the_most_recent_file(self):
        self.add_before()
        self.add_after()
        self.assert_has_both_parts()

    def test_before_references_is_the_most_recent_file(self):
        self.add_after()
        self.add_before()
        self.assert_has_both_parts()

    def test_only_one_part(self):
        self.add_before()
        self.assertEqual({BEFORE}, set(self.article_proc.translations["en"]))

    def test_each_language_has_its_own_parts(self):
        self.add_before()
        self.add_after()
        self.add_file("es_20650.htm", "1", "<p>antes</p>", lang="es")
        self.add_file("es_b20650.htm", "2", "<p>después</p>", lang="es")
        translations = self.article_proc.translations
        self.assertEqual({"en", "es"}, set(translations))
        self.assertIn("antes", translations["es"][BEFORE])
        self.assertIn("después", translations["es"][AFTER])

    def test_most_recent_file_of_the_same_part(self):
        self.add_file("en_20650.htm", "1", "<p>old</p>")
        self.add_file("en_20650.html", "1", "<p>new</p>")
        self.assertIn("new", self.article_proc.translations["en"][BEFORE])

    def test_translation_in_xml_has_body_and_back(self):
        self.add_before()
        self.add_after()
        translations = self.article_proc.translations
        document = Document({"article": {"v040": [{"_": "pt"}]}})
        document.main_html_paragraphs = {
            BEFORE: "<p>Texto</p>",
            "references": [{"text": "<p>Referência</p>", "reference_index": "1"}],
            AFTER: "<p>Contato</p>",
        }
        document._translated_html_by_lang = translations
        document.generate_body_and_back_from_html(translations)

        self.assertFalse(document.exceptions)
        xml = etree.fromstring(document.xml_body_and_back[-1].encode("utf-8"))
        sub_article = xml.find(".//sub-article[@article-type='translation']")
        body = " ".join("".join(sub_article.find("body").itertext()).split())
        back = " ".join("".join(sub_article.find("back").itertext()).split())
        self.assertIn(BODY_TEXT, body)
        self.assertIn(CORRESPONDENCE_TEXT, back)
