from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from article.models import Article
from article.tests.utils import create_sps_pkg
from collection.models import Collection
from journal.models import Journal
from team.models import JournalTeamMember

User = get_user_model()

NAME = "0034-8910-rsp-38-02-24"


def make_zip(acron):
    content = BytesIO()
    with ZipFile(content, "w") as zf:
        zf.writestr(f"{NAME}.xml", f"<article>{acron}</article>")
        zf.writestr(f"{NAME}.pdf", b"%PDF")
    return content.getvalue()


class DownloadPublishedPackageTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        media = override_settings(MEDIA_ROOT=tmp.name)
        media.enable()
        self.addCleanup(media.disable)

        self.user = User.objects.create_superuser(
            username="admin", password="password", email="admin@example.org"
        )
        self.journal = Journal.objects.create(creator=self.user)
        self.scl = self.create_article("scl", self.journal)
        self.psi = self.create_article("psi", self.journal)
        self.client.force_login(self.user)

    def create_article(self, acron, journal, v3="V3", content=True):
        collection = Collection.objects.get_or_create(
            acron=acron, defaults={"creator": self.user}
        )[0]
        sps_pkg = create_sps_pkg(self.user, NAME, pid_v3=v3, collection=collection)
        if content:
            sps_pkg.save_file(f"{NAME}.zip", make_zip(acron))
        article = Article(creator=self.user, journal=journal, pid_v3=v3)
        article.set_collection_pid_v2(sps_pkg.collection_pid_v2)
        article.sps_pkg = sps_pkg
        article.save()
        return article

    def download(self, article_id, **kwargs):
        return self.client.get(
            reverse("article:download_package"), {"article_id": article_id}, **kwargs
        )

    def read(self, response):
        self.assertEqual(200, response.status_code)
        with ZipFile(BytesIO(b"".join(response.streaming_content))) as zf:
            return {name: zf.read(name) for name in zf.namelist()}

    def test_one_folder_by_collection(self):
        response = self.download(self.scl.pk)

        self.assertIn(f"{NAME}.zip", response["Content-Disposition"])
        self.assertEqual(
            {
                f"scl/{NAME}.xml": b"<article>scl</article>",
                f"scl/{NAME}.pdf": b"%PDF",
                f"psi/{NAME}.xml": b"<article>psi</article>",
                f"psi/{NAME}.pdf": b"%PDF",
            },
            self.read(response),
        )

    def test_other_documents_are_not_included(self):
        other = self.create_article("scl", self.journal, v3="OTHER")

        self.assertEqual(
            {f"scl/{NAME}.xml", f"scl/{NAME}.pdf"},
            set(self.read(self.download(other.pk))),
        )

    def test_missing_file_does_not_prevent_the_download(self):
        self.psi.sps_pkg.file.storage.delete(self.psi.sps_pkg.file.name)

        self.assertEqual(
            {f"scl/{NAME}.xml", f"scl/{NAME}.pdf"},
            set(self.read(self.download(self.scl.pk))),
        )

    def test_message_if_there_are_no_files(self):
        article = self.create_article("scl", self.journal, v3="EMPTY", content=False)

        response = self.download(article.pk)

        self.assertRedirects(
            response, reverse("wagtailadmin_home"), fetch_redirect_response=False
        )

    def test_invalid_article_id(self):
        for article_id in ("", "abc", "999999"):
            with self.subTest(article_id):
                response = self.download(article_id, follow=True)
                self.assertEqual(404, response.status_code)

    def test_only_packages_of_the_user_journals(self):
        user = User.objects.create_user(username="member", password="password")
        other_journal = Journal.objects.create(creator=self.user)
        JournalTeamMember.objects.create(
            creator=self.user, user=user, journal=self.journal
        )
        self.psi.journal = other_journal
        self.psi.save()
        self.client.force_login(user)

        with patch(
            "wagtail.admin.auth.user_has_any_page_permission", return_value=True
        ), patch.object(User, "has_perm", return_value=True):
            allowed = self.download(self.scl.pk)
            denied = self.download(self.psi.pk, follow=True)

        self.assertEqual(
            {f"scl/{NAME}.xml", f"scl/{NAME}.pdf"}, set(self.read(allowed))
        )
        self.assertEqual(404, denied.status_code)

    def test_anonymous_user_is_sent_to_login(self):
        self.client.logout()

        response = self.download(self.scl.pk)

        self.assertEqual(302, response.status_code)
        self.assertIn("login", response.url)

    def test_article_page_lists_the_packages(self):
        self.psi.sps_pkg.file.storage.delete(self.psi.sps_pkg.file.name)

        response = self.client.get(
            reverse("wagtailsnippets_article_article:inspect", args=[self.scl.pk])
        )

        self.assertEqual(
            [True, False], [i["has_file"] for i in response.context["packages"]]
        )
        self.assertContains(
            response,
            f'{reverse("article:download_package")}?article_id={self.scl.pk}',
        )
