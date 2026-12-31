from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from article.models import Article, ArticleSource, ArticleTitle, RequestArticleChange
from collection.models import Collection, WebSiteConfiguration
from issue.models import Issue
from journal.models import Journal, OfficialJournal
from package.models import SPSPkg, SPSPkgComponent
from pid_provider import record_elimination
from pid_provider.models import (
    CollectionPidV2,
    FixPidV2,
    OtherPid,
    PidProviderXML,
    PidProviderXMLRegistration,
    PidV3Elimination,
    XMLVersion,
)
from pid_provider.tasks import task_eliminate_pid_provider_xml
from proc.models import ArticleProc, IssueProc, JournalProc
from publication.models import ArticleAvailability
from tracker.models import TaskTracker
from upload.models import Package

User = get_user_model()
POST_DATA = "publication.api.publication.PublicationAPI.post_data"
SEND_TO_CORE = "pid_provider.tasks.task_send_pid_v3_eliminations_to_core.delay"
GET_TOKEN = "publication.api.publication.PublicationAPI.get_token"

# modelos com vínculo para PidProviderXML e o que ocorre com cada um; um
# vínculo novo deve ser incluído aqui e em pid_provider.record_elimination
ELIMINATED = {
    "OtherPid",
    "CollectionPidV2",
    "XMLVersion",
    "FixPidV2",
    "SPSPkg",
    "Article",
    "ArticleSource",
}
KEPT_WITHOUT_LINK = {"PidProviderXMLRegistration"}


class RecordEliminationTestBase(TestCase):
    def setUp(self):
        patcher = patch(SEND_TO_CORE)
        self.mock_send_to_core = patcher.start()
        self.addCleanup(patcher.stop)
        self.user = User.objects.create_superuser(username="admin", password="x")
        self.psi = Collection.objects.create(acron="psi", creator=self.user)
        self.scl = Collection.objects.create(acron="scl", creator=self.user)
        official = OfficialJournal.objects.create(
            title="Psicologia USP", issn_print="0103-6564", creator=self.user
        )
        self.journal = Journal.objects.create(
            official_journal=official, creator=self.user
        )
        self.issue = Issue.objects.create(
            journal=self.journal,
            publication_year="2009",
            volume="20",
            number="3",
            creator=self.user,
        )
        self.issue_procs = {}
        for collection in (self.scl, self.psi):
            journal_proc = JournalProc.objects.create(
                journal=self.journal,
                collection=collection,
                pid=f"pid-{collection.acron}",
                acron="pusp",
                creator=self.user,
            )
            self.issue_procs[collection.acron] = IssueProc.objects.create(
                journal_proc=journal_proc,
                collection=collection,
                issue=self.issue,
                issue_folder="v20n3",
                pid=f"issue-{collection.acron}",
                creator=self.user,
            )
            for purpose in ("QA", "PUBLIC"):
                WebSiteConfiguration.objects.create(
                    collection=collection,
                    purpose=purpose,
                    url=f"https://{purpose}.{collection.acron}.example/",
                    api_url_issue=f"https://{purpose}.{collection.acron}.example/api/v1/issue",
                    enabled=True,
                    creator=self.user,
                )
        self.right = self.create_record("RIGHT", self.scl)
        self.wrong = self.create_record("WRONG", self.psi)

    def create_record(self, v3, collection):
        ppx = PidProviderXML.objects.create(
            v3=v3,
            v2=f"v2-{v3}",
            pkg_name=f"0103-6564-pusp-20-03-{v3}",
            creator=self.user,
        )
        ppx.collections.add(collection)
        version = XMLVersion.objects.create(pid_provider_xml=ppx, creator=self.user)
        in_collection = CollectionPidV2.objects.create(
            pid_provider_xml=ppx,
            collection=collection,
            pid_v2=f"v2-{v3}",
            journal_acron="pusp",
            current_version=version,
            creator=self.user,
        )
        OtherPid.objects.create(
            pid_provider_xml=ppx, pid_type="pid_v3", pid_in_xml="X", creator=self.user
        )
        FixPidV2.objects.create(pid_provider_xml=ppx, creator=self.user)
        PidProviderXMLRegistration.record(self.user, "created", ppx)
        sps_pkg = SPSPkg.objects.create(
            ppx=ppx, collection_pid_v2=in_collection, pid_v3=v3, creator=self.user
        )
        SPSPkgComponent.objects.create(sps_pkg=sps_pkg, creator=self.user)
        ArticleProc.objects.create(
            sps_pkg=sps_pkg, collection=collection, pid=f"v2-{v3}", creator=self.user
        )
        article = Article.objects.create(
            pp_xml=ppx,
            collection_pid_v2=in_collection,
            sps_pkg=sps_pkg,
            pid_v3=v3,
            issue=self.issue,
            journal=self.journal,
            creator=self.user,
        )
        ArticleTitle.objects.create(parent=article, creator=self.user)
        ArticleAvailability.objects.create(article=article, creator=self.user)
        ArticleSource.objects.create(
            pid_provider_xml=ppx, url=f"https://example/{v3}", creator=self.user
        )
        RequestArticleChange.objects.create(article=article, creator=self.user)
        Package.objects.create(article=article, sps_pkg=sps_pkg, creator=self.user)
        return ppx

    def run_task(self, *ids):
        with patch(GET_TOKEN), patch(
            POST_DATA, return_value={"result": "OK", "removed_articles": ["WRONG"]}
        ) as mock_post:
            task_eliminate_pid_provider_xml(
                user_id=self.user.id, pid_provider_xml_ids=list(ids)
            )
        return TaskTracker.objects.latest("created"), mock_post


class EliminateRecordTest(RecordEliminationTestBase):
    def test_everything_linked_to_the_record_is_eliminated(self):
        self.run_task(self.wrong.id)

        for model in (
            PidProviderXML,
            CollectionPidV2,
            XMLVersion,
            OtherPid,
            FixPidV2,
            SPSPkg,
            SPSPkgComponent,
            Article,
            ArticleTitle,
            ArticleAvailability,
            ArticleSource,
            RequestArticleChange,
            ArticleProc,
        ):
            with self.subTest(model=model.__name__):
                # fica somente o do outro registro
                self.assertEqual(model.objects.count(), 1)
        article = Article.objects.get()
        self.assertEqual(article.pp_xml, self.right)
        self.assertEqual(article.sps_pkg.ppx, self.right)
        self.assertEqual(ArticleProc.objects.get().sps_pkg, article.sps_pkg)

    def test_history_and_uploaded_package_are_kept_without_the_link(self):
        self.run_task(self.wrong.id)

        registration = PidProviderXMLRegistration.objects.get(
            pid_provider_xml__isnull=True
        )
        self.assertEqual(registration.pkg_name, "0103-6564-pusp-20-03-WRONG")
        package = Package.objects.get(article__isnull=True)
        self.assertIsNone(package.sps_pkg)

    def test_elimination_is_audited_and_the_command_to_core_is_scheduled(self):
        self.run_task(self.wrong.id)

        audit = PidV3Elimination.objects.get()
        self.assertEqual(audit.creator, self.user)
        self.assertEqual((audit.pid_v3, audit.pid_v2), ("WRONG", "v2-WRONG"))
        self.assertEqual(audit.core_status, "pending")
        self.assertEqual(audit.detail["total_articles"], 1)
        self.assertEqual(audit.detail["collection_pids_v2"], [["psi", "v2-WRONG"]])
        self.mock_send_to_core.assert_called_once()

    def test_every_model_linked_to_the_record_is_handled(self):
        linked = {
            relation.related_model.__name__
            for relation in PidProviderXML._meta.related_objects
        }
        self.assertEqual(linked, ELIMINATED | KEPT_WITHOUT_LINK)

    def test_legacy_items_are_found_by_pid_v3_only_if_it_is_unique(self):
        Article.objects.filter(pid_v3="WRONG").update(
            pp_xml=None, collection_pid_v2=None
        )
        self.assertEqual(record_elimination.get_articles(self.wrong).count(), 1)

        PidProviderXML.objects.create(v3="WRONG", creator=self.user)
        self.assertEqual(record_elimination.get_articles(self.wrong).count(), 0)

    def test_error_keeps_the_record_whole_and_does_not_stop_the_others(self):
        original = record_elimination.PidProviderXML.delete_queryset

        def fail_for_wrong(queryset):
            if queryset.filter(v3="WRONG").exists():
                raise ValueError("failure")
            original(queryset)

        with patch.object(
            PidProviderXML, "delete_queryset", side_effect=fail_for_wrong
        ):
            tracker, _ = self.run_task(self.wrong.id, self.right.id)

        self.assertEqual(PidProviderXML.objects.get(), self.wrong)
        self.assertEqual(PidV3Elimination.objects.get().pid_v3, "RIGHT")
        self.assertEqual(Article.objects.get().pp_xml, self.wrong)
        self.assertEqual(ArticleProc.objects.get().sps_pkg.ppx, self.wrong)
        self.assertEqual(tracker.total_processed, 1)
        self.assertEqual(tracker.detail["1_summary"]["total_errors"], 1)

    def test_repeated_request_is_not_an_error(self):
        self.run_task(self.wrong.id)
        tracker, mock_post = self.run_task(self.wrong.id)
        self.assertEqual(tracker.detail["1_summary"]["total_errors"], 0)
        mock_post.assert_not_called()


class UnpublishArticlesTest(RecordEliminationTestBase):
    def test_issue_of_the_collection_is_synchronized_without_the_article(self):
        tracker, mock_post = self.run_task(self.wrong.id)

        payloads = [call.args[0] for call in mock_post.call_args_list]
        issue_id = self.issue_procs["psi"].bundle_id
        # um por site (QA e PUBLIC) de psi; os de scl não são alterados
        self.assertEqual([item["issue_id"] for item in payloads], [issue_id] * 2)
        for payload in payloads:
            self.assertNotIn("WRONG", payload["articles_id"])
        self.assertIn("removed_articles", str(tracker.detail["3_steps"]))

    def test_issue_is_synchronized_once_for_many_records(self):
        other = self.create_record("OTHER", self.psi)
        _, mock_post = self.run_task(self.wrong.id, other.id)
        self.assertEqual(mock_post.call_count, 2)

    def test_website_failure_is_recorded(self):
        with patch(GET_TOKEN), patch(POST_DATA, return_value={"error": "timeout"}):
            task_eliminate_pid_provider_xml(
                user_id=self.user.id, pid_provider_xml_ids=[self.wrong.id]
            )
        tracker = TaskTracker.objects.latest("created")
        self.assertFalse(tracker.completed)
        self.assertEqual(tracker.detail["1_summary"]["total_errors"], 2)
        self.assertIn("timeout", str(tracker.detail["4_errors"]))
        self.assertFalse(PidProviderXML.objects.filter(v3="WRONG").exists())

    def test_article_without_issue_is_reported(self):
        Article.objects.filter(pid_v3="WRONG").update(issue=None)
        tracker, mock_post = self.run_task(self.wrong.id)
        mock_post.assert_not_called()
        self.assertEqual(tracker.detail["4_errors"][0]["item"], "WRONG")
        self.assertFalse(Article.objects.filter(pid_v3="WRONG").exists())


class ResumeEliminationTest(RecordEliminationTestBase):
    def test_continuation_receives_records_and_issues_that_are_missing(self):
        # relógio: a execução passa do orçamento depois do primeiro registro
        with patch(
            "tracker.execution.resumable.Resumption.should_stop",
            autospec=True,
            side_effect=stop_after_first_item,
        ), patch.object(
            task_eliminate_pid_provider_xml,
            "apply_async",
            return_value=SimpleNamespace(id="next"),
        ) as mock_apply:
            _, mock_post = self.run_task(self.wrong.id, self.right.id)

        mock_post.assert_not_called()
        kwargs = mock_apply.call_args.kwargs["kwargs"]
        self.assertEqual(
            kwargs["checkpoint"],
            {
                "pending": [self.right.id],
                "issue_proc_ids": [self.issue_procs["psi"].id],
            },
        )

        with patch(GET_TOKEN), patch(
            POST_DATA, return_value={"result": "OK"}
        ) as mock_post:
            task_eliminate_pid_provider_xml(**kwargs)
        self.assertFalse(PidProviderXML.objects.exists())
        # QA e PUBLIC de psi e de scl
        self.assertEqual(mock_post.call_count, 4)


def stop_after_first_item(resumption):
    if resumption.done >= 1:
        resumption.stopped_by = "time_budget"
    return resumption.stopped
