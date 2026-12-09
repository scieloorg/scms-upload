"""
Pacote depositado uma única vez e multiplicado por coleção: um XML /
SPSPkg / Article por coleção (PackageInCollection). O impedimento de uma
coleção não impede as demais.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from packtools.sps.pid_provider.xml_sps_lib import XMLWithPre

from upload import choices
from upload.models import Package, PackageInCollection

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

        self.assertEqual(
            mock_generate.call_args.kwargs["issue_pid"], "4321-876520240001"
        )
        self.assertEqual(xml_with_pre.v2, "S4321-87652024000100005")
        self.assertEqual(xml_with_pre.collection, "arg")


class PackagePrepareSPSPackageTest(SimpleTestCase):
    @patch.object(Package, "save")
    @patch.object(Package, "get_packages_in_collections")
    def test_prepares_all_collections_without_interruption(self, mock_items, mock_save):
        failing = MagicMock(collection_acron="arg")
        failing.prepare_sps_package.side_effect = ValueError("arg failed")
        ok = MagicMock(collection_acron="scl")
        ok.prepare_sps_package.return_value = ok
        ok.sps_pkg = None
        ok.article = None
        missing = ValueError("psi has no history")
        mock_items.return_value = ([failing, ok], [missing])

        package = Package()
        prepared, errors = package.prepare_sps_package(
            MagicMock(), MagicMock(), xml_file_changed=False
        )

        self.assertEqual(prepared, [ok])
        self.assertEqual(
            [str(e) for e in errors], ["psi has no history", "arg failed"]
        )
        failing.start.return_value.finish.assert_called_once()
        mock_save.assert_called_once()


def _ready(acron, registered_in_core=True):
    return SimpleNamespace(
        collection=SimpleNamespace(acron=acron),
        collection_acron=acron,
        is_linked_to_collection=True,
        article=object(),
        sps_pkg=SimpleNamespace(
            registered_in_core=registered_in_core,
            valid_components=True,
            valid_texts=True,
        ),
    )


class PackageAnalyzeSPSPackageTest(SimpleTestCase):
    def _analyze(self, items, errors=(), public_collections=None, public=True):
        package = Package(status=choices.PACKAGE_STATUS_READY_TO_PREVIEW)
        with patch("upload.models.PkgValidationResult.objects.filter") as results:
            results.return_value.iterator.return_value = []
            return package.analyze_sps_package(
                qa=True,
                public=public,
                xml_changed=False,
                items=items,
                collection_errors=list(errors),
                public_collections=public_collections,
            )

    def test_collection_not_prepared_does_not_block_the_others(self):
        not_linked = _ready("arg")
        not_linked.is_linked_to_collection = False

        response = self._analyze(
            [not_linked, _ready("scl")], errors=[ValueError("mex has no PID")]
        )

        self.assertEqual(response["collections"], {"scl": ["QA", "PUBLIC"]})
        self.assertEqual(response["websites"], ["QA", "PUBLIC"])
        self.assertEqual(
            response["new_status"], choices.PACKAGE_STATUS_READY_TO_PUBLISH
        )
        self.assertEqual(
            response["result"]["errors"],
            ["mex has no PID", "SPS Package was not created for arg"],
        )

    def test_public_only_in_the_collections_allowed_by_their_rules(self):
        scl = _ready("scl")
        response = self._analyze(
            [_ready("psi"), scl], public_collections=[scl.collection]
        )

        self.assertEqual(
            response["collections"], {"psi": ["QA"], "scl": ["QA", "PUBLIC"]}
        )
        self.assertEqual(response["websites"], ["QA", "PUBLIC"])

    def test_without_public_publication(self):
        response = self._analyze([_ready("psi"), _ready("scl")], public=False)

        self.assertEqual(response["collections"], {"psi": ["QA"], "scl": ["QA"]})
        self.assertEqual(response["websites"], ["QA"])
        self.assertEqual(
            response["new_status"], choices.PACKAGE_STATUS_READY_TO_PREVIEW
        )

    def test_collection_not_registered_in_core_is_not_published(self):
        response = self._analyze([_ready("psi", registered_in_core=False), _ready("scl")])

        self.assertEqual(
            response["collections"], {"psi": ["QA"], "scl": ["QA", "PUBLIC"]}
        )
        self.assertEqual(len(response["result"]["blocking_errors"]), 1)
        self.assertIn("psi", str(response["result"]["blocking_errors"][0]))

    def test_no_collection_ready_blocks_the_package(self):
        response = self._analyze([], errors=[ValueError("scl has no PID")])

        self.assertEqual(response["websites"], [])
        self.assertEqual(response["collections"], {})
        self.assertEqual(
            response["new_status"], choices.PACKAGE_STATUS_PENDING_CORRECTION
        )
        self.assertIn("scl has no PID", response["result"]["blocking_errors"])
