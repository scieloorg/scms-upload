"""
Pacote depositado uma única vez e multiplicado por coleção vigente do
periódico: um XML / SPSPkg / Article por coleção (PackageInCollection).
"""

from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre

from collection.models import Collection
from issue.models import Issue
from journal.models import Journal, JournalCollection, JournalHistory
from proc.models import IssueProc, JournalProc
from upload.models import (
    Package,
    PackageCollectionsError,
    PackageInCollection,
    get_issue_procs_of_current_collections,
)

XML = """<article xmlns:xlink="http://www.w3.org/1999/xlink" article-type="research-article" dtd-version="1.1" specific-use="sps-1.9" xml:lang="en">
<front>
<journal-meta>
<journal-id journal-id-type="publisher-id">abc</journal-id>
<issn pub-type="epub">1234-5678</issn>
</journal-meta>
<article-meta>
<article-id pub-id-type="publisher-id" specific-use="scielo-v2">{v2}</article-id>
<volume>10</volume>
<issue>1</issue>
<fpage>5</fpage>
<pub-date date-type="collection" publication-format="electronic"><year>2024</year></pub-date>
</article-meta>
</front>
</article>"""


def _xml_with_pre(v2):
    for item in XMLWithPre.create(xml_content=XML.format(v2=v2)):
        return item


def _package_in_collection(issue_pid, collection_acron, journal_acron):
    package = MagicMock(sps_pkg_id=None, article=None)
    issue_proc = MagicMock(pid=issue_pid)
    issue_proc.collection.acron = collection_acron
    issue_proc.journal_proc.acron = journal_acron
    return PackageInCollection(package, issue_proc)


class PackageInCollectionCompleteXMLTest(SimpleTestCase):
    def test_sets_collection_journal_acron_and_keeps_pid_v2_of_the_issue(self):
        item = _package_in_collection("1234-567820240001", "psi", "rpsi")
        xml_with_pre = _xml_with_pre("S1234-56782024000100005")

        item.complete_xml(MagicMock(), xml_with_pre)

        self.assertEqual(xml_with_pre.collection, "psi")
        self.assertEqual(xml_with_pre.journal_acron, "rpsi")
        self.assertEqual(xml_with_pre.v2, "S1234-56782024000100005")

    @patch("upload.models.PidV2Generator.generate")
    def test_generates_pid_v2_with_the_issue_pid_of_the_collection(self, mock_generate):
        # pid v2 do XML é de outro fascículo (PID do fascículo de outra coleção)
        mock_generate.return_value = "S4321-87652024000100005"
        item = _package_in_collection("4321-876520240001", "arg", "abc")
        xml_with_pre = _xml_with_pre("S1234-56782024000100005")

        item.complete_xml(MagicMock(), xml_with_pre)

        self.assertEqual(mock_generate.call_args.kwargs["issue_pid"], "4321-876520240001")
        self.assertEqual(xml_with_pre.v2, "S4321-87652024000100005")
        self.assertEqual(xml_with_pre.collection, "arg")


class PackagePrepareSPSPackageTest(SimpleTestCase):
    @patch.object(Package, "save")
    @patch.object(Package, "get_packages_in_collections")
    def test_processes_all_collections_and_raises_at_the_end(self, mock_items, mock_save):
        failing = MagicMock(collection_acron="arg")
        failing.prepare_sps_package.side_effect = ValueError("arg failed")
        ok = MagicMock(collection_acron="scl")
        ok.prepare_sps_package.return_value = ok
        ok.sps_pkg = None
        ok.article = None
        missing = ValueError("psi has no history")
        mock_items.return_value = ([failing, ok], [missing])

        package = Package()
        with self.assertRaises(PackageCollectionsError) as ctx:
            package.prepare_sps_package(MagicMock(), MagicMock(), xml_file_changed=False)

        ok.prepare_sps_package.assert_called_once()
        self.assertEqual(
            [str(e) for e in ctx.exception.errors],
            ["psi has no history", "arg failed"],
        )
        mock_save.assert_called_once()


class GetIssueProcsOfCurrentCollectionsTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="multi")
        self.journal = Journal.objects.create(creator=self.user)
        self.issue = Issue.objects.create(
            creator=self.user, journal=self.journal, volume="10", number="1",
            publication_year="2024",
        )

    def _collection(self, acron, history=True, issue_pid=None, interrupted=False):
        collection = Collection.get_or_create(acron=acron, name=acron, user=self.user)
        journal_proc = JournalProc.objects.create(
            creator=self.user, collection=collection, journal=self.journal,
            pid="1234-5678",
        )
        journal_collection = JournalCollection.create(self.user, collection, self.journal)
        if history:
            JournalHistory.create(self.user, journal_collection, "ADMITTED", "2000", "1", "1")
        if interrupted:
            JournalHistory.create(self.user, journal_collection, "INTERRUPTED", "2010", "1", "1")
        if issue_pid:
            IssueProc.objects.create(
                creator=self.user, collection=collection, journal_proc=journal_proc,
                issue=self.issue, pid=issue_pid,
            )
        return collection

    def test_current_collections_with_issue_pid_and_blocking_reasons(self):
        scl = self._collection("scl", issue_pid="1234-567820240001")
        psi = self._collection("psi", issue_pid="1234-567820240001")
        self._collection("arg", history=False, issue_pid="1234-567820240001")
        self._collection("mex")  # vigente, sem PID do fascículo no core
        self._collection("cub", interrupted=True)  # não vigente: ignorada

        issue_procs, errors = get_issue_procs_of_current_collections(
            self.journal, self.issue
        )

        self.assertEqual([item.collection for item in issue_procs], [psi, scl])
        messages = " ".join(str(e) for e in errors)
        self.assertEqual(len(errors), 2)
        self.assertIn("arg", messages)
        self.assertIn("for the collection mex", messages)
        self.assertNotIn("cub", messages)
