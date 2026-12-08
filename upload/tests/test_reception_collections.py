"""
Coleções do pacote identificadas na recepção do XML: aquelas em que o
periódico do XML está ativo (vigente) na data da recepção e em que o
fascículo tem PID na coleção.
"""

from datetime import date

import pytest
from django.contrib.auth import get_user_model
from django.test import TestCase

from collection.models import Collection
from issue.models import Issue
from journal.models import Journal, JournalCollection, JournalHistory
from proc.models import IssueProc, JournalProc
from upload.controller import PackageDataError, _identify_collections
from upload.models import Package, identify_package_collections

RECEPTION_DATE = date(2026, 12, 7)


class ReceptionCollectionsTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="multi")
        self.journal = Journal.objects.create(creator=self.user)
        self.issue = Issue.objects.create(
            creator=self.user,
            journal=self.journal,
            volume="10",
            number="1",
            publication_year="2024",
        )

    def _collection(self, acron, events=(("ADMITTED", "2000"),), issue_pid=None):
        collection = Collection.objects.create(creator=self.user, acron=acron)
        journal_proc = JournalProc.objects.create(
            creator=self.user,
            collection=collection,
            journal=self.journal,
            pid="1234-5678",
        )
        journal_collection = JournalCollection.create(
            self.user, collection, self.journal
        )
        for event_type, year in events:
            JournalHistory.create(
                self.user, journal_collection, event_type, year, "1", "1"
            )
        if issue_pid:
            IssueProc.objects.create(
                creator=self.user,
                collection=collection,
                journal_proc=journal_proc,
                issue=self.issue,
                pid=issue_pid,
            )
        return collection

    def test_active_collections_with_issue_pid(self):
        scl = self._collection("scl", issue_pid="1234-567820240001")
        psi = self._collection("psi", issue_pid="1234-567820240001")
        self._collection("arg", events=(), issue_pid="1234-567820240001")
        self._collection("mex")  # ativo, sem PID do fascículo no core
        self._collection(
            "cub", events=(("ADMITTED", "2000"), ("INTERRUPTED", "2010"))
        )  # não ativo: ignorada

        collections, errors = identify_package_collections(
            self.journal, self.issue, RECEPTION_DATE
        )

        self.assertEqual(collections, [psi, scl])
        messages = " ".join(str(e) for e in errors)
        self.assertEqual(len(errors), 2)
        self.assertIn("arg", messages)
        self.assertIn("for the collection mex", messages)
        self.assertNotIn("cub", messages)

    def test_interruption_after_the_reception_is_ignored(self):
        scl = self._collection(
            "scl",
            events=(("ADMITTED", "2000"), ("INTERRUPTED", "2030")),
            issue_pid="1234-567820240001",
        )

        collections, errors = identify_package_collections(
            self.journal, self.issue, RECEPTION_DATE
        )

        self.assertEqual(collections, [scl])
        self.assertEqual(errors, [])

    def test_reception_records_collections_and_excluded_reasons(self):
        scl = self._collection("scl", issue_pid="1234-567820240001")
        self._collection("mex")
        response = {"journal": self.journal, "issue": self.issue}

        _identify_collections(response, RECEPTION_DATE)

        self.assertEqual(response["collections"], [scl])
        self.assertEqual(len(response["collection_errors"]), 1)
        self.assertIn("mex", response["collection_errors"][0])

    def test_reception_is_blocked_without_active_collection(self):
        self._collection(
            "scl",
            events=(("ADMITTED", "2000"), ("INTERRUPTED", "2010")),
            issue_pid="1234-567820240001",
        )
        self._collection("arg", events=())
        response = {"journal": self.journal, "issue": self.issue}

        with self.assertRaises(PackageDataError) as ctx:
            _identify_collections(response, RECEPTION_DATE)

        self.assertIn("is not active in any collection", str(ctx.exception))
        self.assertIn("arg", str(ctx.exception))
        self.assertEqual(response["collections"], [])

    def test_package_keeps_the_collections_identified_on_reception(self):
        scl = self._collection("scl", issue_pid="1234-567820240001")
        psi = self._collection("psi", issue_pid="4321-876520240001")
        self._collection("arg", issue_pid="1111-222220240001")
        package = Package.objects.create(
            creator=self.user, journal=self.journal, issue=self.issue
        )

        # recebido antes da identificação das coleções: as do periódico
        self.assertEqual(
            [item.acron for item in package.get_collections()],
            ["arg", "psi", "scl"],
        )

        package.receive_collections(self.user, [scl, psi], ["arg: no history"])

        self.assertEqual(package.get_collections(), [psi, scl])
        issue_procs, errors = package.get_issue_procs()
        self.assertEqual(
            [item.pid for item in issue_procs],
            ["4321-876520240001", "1234-567820240001"],
        )
        self.assertEqual(errors, [])
        event = package.upload_proc_result.get(name="identify collections")
        self.assertFalse(event.completed)
        self.assertEqual(event.detail["collections"], ["scl", "psi"])
        self.assertEqual(event.detail["excluded"], ["arg: no history"])

    def test_package_in_collection_uses_the_issue_pid_of_the_collection(self):
        scl = self._collection("scl", issue_pid="1234-567820240001")
        psi = self._collection("psi", issue_pid="4321-876520240001")
        package = Package.objects.create(
            creator=self.user, journal=self.journal, issue=self.issue
        )
        package.receive_collections(self.user, [scl, psi])

        items, errors = package.get_packages_in_collections()

        self.assertEqual(
            [(item.collection_acron, item.issue_proc.pid) for item in items],
            [("psi", "4321-876520240001"), ("scl", "1234-567820240001")],
        )
        self.assertEqual(package.in_collection(scl).issue_proc.pid, "1234-567820240001")
        with pytest.raises(IssueProc.DoesNotExist):
            package.in_collection(
                Collection.objects.create(creator=self.user, acron="cub")
            )
