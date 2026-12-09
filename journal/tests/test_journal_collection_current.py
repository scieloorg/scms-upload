"""
Testes para JournalCollection.is_current e get_current_collections: o pacote
ingressado uma única vez é publicado em todas as coleções vigentes.
"""

from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase

from collection.models import Collection
from journal.exceptions import JournalCurrentCollectionsError, JournalHistoryNotFoundError
from journal.models import Journal, JournalCollection, JournalHistory


class JournalCollectionCurrentTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="user")
        self.scl = Collection.objects.create(creator=self.user, acron="scl")
        self.psi = Collection.objects.create(creator=self.user, acron="psi")
        self.arg = Collection.objects.create(creator=self.user, acron="arg")
        self.journal = Journal.objects.create(creator=self.user)

    def _journal_collection(self, collection, *events):
        journal_collection = JournalCollection.create(self.user, collection, self.journal)
        for event_type, year, month, day in events:
            JournalHistory.create(
                self.user, journal_collection, event_type, year, month, day
            )
        return journal_collection

    def test_admitted_is_current(self):
        jc = self._journal_collection(self.scl, ("ADMITTED", "2000", "1", "1"))
        self.assertTrue(jc.is_current())

    def test_without_history_raises(self):
        jc = self._journal_collection(self.scl)
        with self.assertRaises(JournalHistoryNotFoundError):
            jc.is_current()

    def test_interrupted_after_admission_is_not_current(self):
        jc = self._journal_collection(
            self.scl,
            ("ADMITTED", "2000", "1", "1"),
            ("INTERRUPTED", "2010", "1", "1"),
        )
        self.assertFalse(jc.is_current())

    def test_readmitted_is_current_with_numeric_month_order(self):
        # mês "10" é posterior a "9" (texto ordenaria ao contrário)
        jc = self._journal_collection(
            self.scl,
            ("ADMITTED", "2000", "1", "1"),
            ("INTERRUPTED", "2010", "9", "1"),
            ("ADMITTED", "2010", "10", "1"),
        )
        self.assertTrue(jc.is_current())

    def test_interrupted_prevails_on_same_date(self):
        jc = self._journal_collection(
            self.scl,
            ("ADMITTED", "2010", "1", "1"),
            ("INTERRUPTED", "2010", "1", "1"),
        )
        self.assertFalse(jc.is_current())

    def test_get_current_collections(self):
        self._journal_collection(self.scl, ("ADMITTED", "2000", "1", "1"))
        self._journal_collection(self.psi, ("ADMITTED", "2005", "1", "1"))
        self._journal_collection(
            self.arg,
            ("ADMITTED", "2000", "1", "1"),
            ("INTERRUPTED", "2010", "1", "1"),
        )
        self.assertEqual(
            JournalCollection.get_current_collections(self.journal),
            [self.psi, self.scl],
        )

    def test_get_current_collections_raises_after_evaluating_all(self):
        # coleção sem histórico: motivo de bloqueio; as demais são avaliadas
        self._journal_collection(self.arg)
        self._journal_collection(self.scl, ("ADMITTED", "2000", "1", "1"))
        self._journal_collection(self.psi, ("ADMITTED", "2005", "1", "1"))
        with self.assertRaises(JournalCurrentCollectionsError) as ctx:
            JournalCollection.get_current_collections(self.journal)
        self.assertEqual(ctx.exception.current_collections, [self.psi, self.scl])
        self.assertEqual(
            [e.collection for e in ctx.exception.errors], [self.arg]
        )

    def test_event_after_the_reference_date_is_ignored(self):
        # interrupção posterior à recepção não altera a situação na recepção
        jc = self._journal_collection(
            self.scl,
            ("ADMITTED", "2000", "1", "1"),
            ("INTERRUPTED", "2030", "1", "1"),
        )
        self.assertTrue(jc.is_current(date(2026, 12, 7)))
        self.assertFalse(jc.is_current())

    def test_without_history_until_the_reference_date_raises(self):
        jc = self._journal_collection(self.scl, ("ADMITTED", "2030", "1", "1"))
        with self.assertRaises(JournalHistoryNotFoundError):
            jc.is_current(date(2026, 12, 7))

    def test_get_current_collections_on_date(self):
        self._journal_collection(self.scl, ("ADMITTED", "2000", "1", "1"))
        self._journal_collection(
            self.psi,
            ("ADMITTED", "2000", "1", "1"),
            ("INTERRUPTED", "2026", "6", "1"),
        )
        self.assertEqual(
            JournalCollection.get_current_collections(
                self.journal, date(2026, 5, 31)
            ),
            [self.psi, self.scl],
        )
        self.assertEqual(
            JournalCollection.get_current_collections(
                self.journal, date(2026, 12, 7)
            ),
            [self.scl],
        )
