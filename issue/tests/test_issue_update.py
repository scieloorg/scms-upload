from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from collection.models import Collection
from issue.models import Issue
from journal.models import Journal, JournalCollection, JournalHistory
from migration.controller import create_or_update_issue
from migration.models import MigratedIssue
from proc.models import IssueProc, JournalProc
from proc.source_core_api import process_issue_result


class IssueUpdateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="issue-review")
        self.collection = Collection.get_or_create(
            acron="scl", name="SciELO Brasil", user=self.user
        )
        self.journal = Journal.objects.create(creator=self.user)
        self.journal_proc = JournalProc.objects.create(
            creator=self.user,
            collection=self.collection,
            journal=self.journal,
            pid="1234-5678",
        )

    def test_classic_remigration_updates_linked_issue_without_duplicates(self):
        issue = Issue.objects.create(
            creator=self.user,
            journal=self.journal,
            volume="10",
            number="1",
            supplement="2",
            publication_year="2024",
            order=7,
            issue_pid_suffix="0007",
        )
        migrated = MigratedIssue.objects.create(creator=self.user, data={})
        issue_proc = IssueProc.objects.create(
            creator=self.user,
            collection=self.collection,
            journal_proc=self.journal_proc,
            issue=issue,
            migrated_data=migrated,
        )
        classic = MagicMock(
            journal="1234-5678",
            publication_year="2024",
            volume="10",
            number=None,
            supplement=None,
            total_documents=0,
            order="0007",
            issue_label="v10",
            sections_by_code={},
        )

        with patch("migration.controller.classic_ws.Issue", return_value=classic):
            for _ in range(2):
                result = create_or_update_issue(
                    self.user, issue_proc, True, JournalProc
                )
                self.assertEqual(result.pk, issue.pk)

        issue.refresh_from_db()
        issue_proc.refresh_from_db()
        self.assertEqual(Issue.objects.count(), 1)
        self.assertEqual(issue_proc.issue_id, issue.pk)
        self.assertIsNone(issue.number)
        self.assertIsNone(issue.supplement)
        self.assertTrue(issue.is_continuous_publishing_model)
        self.assertEqual((issue.order, issue.issue_pid_suffix), (7, "0007"))

    def test_core_sync_updates_fields_and_preserves_identity_and_audit(self):
        data = dict(
            volume="10",
            number="1",
            supplement=None,
            year="2024",
            order=7,
            issue_pid_suffix="0007",
            total_documents=10,
            is_continuous_publishing_model=True,
            legacy_issue=[{"pid": "1234-567820240007", "collection": "scl"}],
        )
        process_issue_result(self.user, self.journal, data)
        issue = Issue.objects.get(journal=self.journal)
        self.assertEqual(issue.total_documents, 10)
        self.assertTrue(issue.is_continuous_publishing_model)
        editor = get_user_model().objects.create_user(username="issue-editor")
        data.update(
            order=None,
            issue_pid_suffix=None,
            total_documents=0,
            is_continuous_publishing_model=False,
        )

        process_issue_result(editor, self.journal, data)

        issue.refresh_from_db()
        self.assertEqual(Issue.objects.count(), 1)
        issue_proc = IssueProc.objects.get()
        self.assertEqual(issue_proc.issue_id, issue.pk)
        # PID do fascículo obtido do core (legacy_issue)
        self.assertEqual(issue_proc.pid, "1234-567820240007")
        self.assertEqual(issue.total_documents, 0)
        self.assertFalse(issue.is_continuous_publishing_model)
        self.assertEqual((issue.order, issue.issue_pid_suffix), (7, "0007"))
        self.assertEqual(
            (issue.creator_id, issue.updated_by_id), (self.user.pk, editor.pk)
        )

    def test_core_sync_without_issue_pid_does_not_create_issue_proc(self):
        # o Upload não monta o PID do fascículo: sem legacy_issue da coleção
        # o IssueProc não é criado
        from proc.exceptions import IssuePidMismatchError

        data = dict(
            volume="10",
            number="1",
            supplement=None,
            year="2024",
            order=7,
            issue_pid_suffix="0007",
            legacy_issue=[],
        )
        with self.assertRaises(IssuePidMismatchError) as ctx:
            process_issue_result(self.user, self.journal, data)
        self.assertEqual(ctx.exception.missing_collections, ["scl"])
        self.assertFalse(IssueProc.objects.exists())

    def _core_data(self, pid):
        return dict(
            volume="10",
            number="1",
            supplement=None,
            year="2024",
            order=1,
            issue_pid_suffix="0001",
            legacy_issue=[{"pid": pid, "collection": "scl"}],
        )

    def _issue(self):
        return Issue.objects.create(
            creator=self.user,
            journal=self.journal,
            volume="10",
            number="1",
            publication_year="2024",
        )

    def _issue_proc(self, issue, pid, collection=None, journal_proc=None):
        return IssueProc.objects.create(
            creator=self.user,
            collection=collection or self.collection,
            journal_proc=journal_proc or self.journal_proc,
            issue=issue,
            pid=pid,
        )

    def test_core_sync_reports_existing_issue_proc_with_divergent_pid(self):
        # IssueProc com PID montado pelo Upload: a divergência é levantada e
        # o PID não é alterado (a correção é feita no core)
        from proc.exceptions import IssuePidMismatchError

        issue_proc = self._issue_proc(self._issue(), "1234-567820240002")

        with self.assertRaises(IssuePidMismatchError) as ctx:
            process_issue_result(self.user, self.journal, self._core_data("1234-567820240001"))

        self.assertEqual(
            ctx.exception.conflicts,
            [{
                "collection": "scl",
                "issue_proc_id": issue_proc.id,
                "local_pid": "1234-567820240002",
                "core_pid": "1234-567820240001",
            }],
        )
        issue_proc.refresh_from_db()
        self.assertEqual(issue_proc.pid, "1234-567820240002")
        self.assertEqual(IssueProc.objects.count(), 1)

    def test_core_sync_reports_multiple_issue_procs_and_processes_other_collections(self):
        # na coleção scl, um IssueProc do fascículo (PID errado) e outro com
        # o PID do core: anotado em multiple; a coleção arg é processada
        from proc.exceptions import IssuePidMismatchError

        issue = self._issue()
        wrong = self._issue_proc(issue, "1234-567820240002")
        other_issue = Issue.objects.create(
            creator=self.user, journal=self.journal, volume="11", number="1",
            publication_year="2024",
        )
        with_core_pid = self._issue_proc(other_issue, "1234-567820240001")
        arg = Collection.get_or_create(acron="arg", name="SciELO Argentina", user=self.user)
        arg_journal_proc = JournalProc.objects.create(
            creator=self.user, collection=arg, journal=self.journal, pid="4321-8765"
        )
        data = self._core_data("1234-567820240001")
        data["legacy_issue"].append({"pid": "4321-876520240001", "collection": "arg"})

        with self.assertRaises(IssuePidMismatchError) as ctx:
            process_issue_result(self.user, self.journal, data)

        multiple = ctx.exception.multiple
        self.assertEqual(len(multiple), 1)
        self.assertEqual(multiple[0]["collection"], "scl")
        self.assertEqual(
            sorted(item["issue_proc_id"] for item in multiple[0]["issue_procs"]),
            sorted([wrong.id, with_core_pid.id]),
        )
        self.assertEqual(ctx.exception.conflicts, [])
        self.assertEqual(ctx.exception.missing_collections, [])
        # a outra coleção não é interrompida
        arg_issue_proc = IssueProc.objects.get(collection=arg)
        self.assertEqual(
            (arg_issue_proc.pid, arg_issue_proc.issue_id, arg_issue_proc.journal_proc_id),
            ("4321-876520240001", issue.id, arg_journal_proc.id),
        )

    def test_core_sync_links_existing_issue_proc_with_core_pid(self):
        # IssueProc com o PID do core, ainda sem Issue (ex.: migrado):
        # recebe o vínculo; nenhum IssueProc novo é criado
        issue_proc = IssueProc.objects.create(
            creator=self.user, collection=self.collection, pid="1234-567820240001"
        )
        process_issue_result(self.user, self.journal, self._core_data("1234-567820240001"))

        issue_proc.refresh_from_db()
        self.assertEqual(IssueProc.objects.count(), 1)
        self.assertEqual(issue_proc.issue, Issue.objects.get(journal=self.journal))
        self.assertEqual(issue_proc.journal_proc_id, self.journal_proc.id)

    def test_core_sync_does_not_move_core_pid_from_another_issue(self):
        # o PID do core já está no IssueProc de outro Issue: não é reatribuído
        from proc.exceptions import IssuePidMismatchError

        other_issue = Issue.objects.create(
            creator=self.user, journal=self.journal, volume="11", number="1",
            publication_year="2024",
        )
        issue_proc = self._issue_proc(other_issue, "1234-567820240001")

        with self.assertRaises(IssuePidMismatchError) as ctx:
            process_issue_result(self.user, self.journal, self._core_data("1234-567820240001"))

        self.assertEqual(len(ctx.exception.multiple), 1)
        issue_proc.refresh_from_db()
        self.assertEqual(issue_proc.issue_id, other_issue.id)
        self.assertEqual(IssueProc.objects.count(), 1)


class IssueProcGetIssuePidTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="issue-pid")
        self.journal = Journal.objects.create(creator=self.user)
        self.issue = Issue.objects.create(
            creator=self.user, journal=self.journal, volume="10", number="1",
            publication_year="2024",
        )
        self.scl = Collection.get_or_create(acron="scl", name="SciELO Brasil", user=self.user)
        self.arg = Collection.get_or_create(acron="arg", name="SciELO Argentina", user=self.user)

    def _issue_proc(self, collection, pid):
        return IssueProc.objects.create(
            creator=self.user, collection=collection, issue=self.issue, pid=pid
        )

    def test_returns_none_without_issue_proc(self):
        self.assertIsNone(IssueProc.get_issue_pid(self.issue))

    def test_returns_pid_shared_by_collections(self):
        self._issue_proc(self.scl, "1234-567820240001")
        self._issue_proc(self.arg, "1234-567820240001")
        self.assertEqual(IssueProc.get_issue_pid(self.issue), "1234-567820240001")

    def test_ignores_issue_proc_without_pid(self):
        self._issue_proc(self.scl, None)
        self._issue_proc(self.arg, "")
        self.assertFalse(IssueProc.has_issue_pid(self.issue))
        self.assertIsNone(IssueProc.get_issue_pid(self.issue))

    def test_has_issue_pid(self):
        self._issue_proc(self.scl, "")
        self._issue_proc(self.arg, "1234-567820240001")
        self.assertTrue(IssueProc.has_issue_pid(self.issue))
        self.assertEqual(IssueProc.get_issue_pid(self.issue), "1234-567820240001")

    def test_raises_when_collections_have_different_pids(self):
        # não escolhe um IssueProc qualquer
        from proc.exceptions import IssuePidMismatchError

        self._issue_proc(self.scl, "1234-567820240001")
        self._issue_proc(self.arg, "4321-876520240001")
        with self.assertRaises(IssuePidMismatchError):
            IssueProc.get_issue_pid(self.issue)
        self.assertEqual(
            IssueProc.get_issue_pid(self.issue, collection=self.arg),
            "4321-876520240001",
        )


class UploadIssueDataCheckerTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="upload-issue")
        self.collection = Collection.get_or_create(
            acron="scl", name="SciELO Brasil", user=self.user
        )
        self.journal = Journal.objects.create(creator=self.user)
        JournalProc.objects.create(
            creator=self.user, collection=self.collection, journal=self.journal,
            pid="1234-5678",
        )
        self.journal_collection = JournalCollection.create(
            self.user, self.collection, self.journal
        )
        JournalHistory.create(
            self.user, self.journal_collection, "ADMITTED", "2000", "1", "1"
        )
        self.issue = Issue.objects.create(
            creator=self.user, journal=self.journal, volume="10", number="1",
            publication_year="2024",
        )

    def _checker(self):
        from upload.controller import UploadIssueDataChecker

        return UploadIssueDataChecker(
            journal=self.journal, publication_year="2024", volume="10",
            suppl=None, number="1", user=self.user,
        )

    @patch("proc.source_core_api.fetch_and_create_issues")
    def test_rejects_issue_without_pid_from_core(self, mock_fetch):
        # Issue existe, mas o core não informou o PID: o Upload não o gera
        from proc.exceptions import IssuePidMismatchError
        from upload.controller import PackageDataError

        mock_fetch.return_value = [IssuePidMismatchError(self.issue, ["scl"], [])]
        response = {}
        with self.assertRaises(PackageDataError) as ctx:
            self._checker().check(response)
        self.assertIn("no PID registered on core", str(ctx.exception))
        self.assertIsNone(response["issue"])
        self.assertFalse(IssueProc.objects.exists())

    @patch("proc.source_core_api.fetch_and_create_issues")
    def test_accepts_issue_with_pid_from_core(self, mock_fetch):
        IssueProc.objects.create(
            creator=self.user, collection=self.collection, issue=self.issue,
            pid="1234-567820240001",
        )
        response = {}
        self._checker().check(response)
        self.assertEqual(response["issue"], self.issue)
        mock_fetch.assert_not_called()

    @patch("proc.source_core_api.fetch_and_create_issues")
    def test_rejects_issue_proc_with_empty_pid(self, mock_fetch):
        # IssueProc sem PID não basta: falharia depois na geração do pid_v2
        from upload.controller import PackageDataError

        mock_fetch.return_value = []
        for pid in (None, ""):
            IssueProc.objects.all().delete()
            IssueProc.objects.create(
                creator=self.user, collection=self.collection, issue=self.issue,
                pid=pid,
            )
            response = {}
            with self.assertRaises(PackageDataError):
                self._checker().check(response)
            self.assertIsNone(response["issue"])
