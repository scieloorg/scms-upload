from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from journal.models import Journal, Subject

User = get_user_model()

PREVIOUS = ("journal", "0016_update_journal_acron_from_journal_proc")
CODE = "Human Sciences"


class UniqueSubjectTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="subject")

    def test_one_subject_per_code(self):
        Subject.create_or_update(self.user, CODE)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Subject.objects.create(creator=self.user, code=CODE)

    def test_updates_registered_subject(self):
        subject = Subject.create_or_update(self.user, CODE)
        found = Subject.create_or_update(self.user, CODE)
        self.assertEqual(found, subject)
        self.assertEqual(found.updated_by, self.user)

    def test_uses_subject_created_by_concurrent_task(self):
        """O Subject é criado por outra tarefa entre a consulta e a criação."""
        subject = Subject.create_or_update(self.user, CODE)
        with patch.object(Subject, "get", side_effect=[Subject.DoesNotExist, subject]):
            found = Subject.create_or_update(self.user, CODE)
        self.assertEqual(found, subject)
        self.assertEqual(Subject.objects.filter(code=CODE).count(), 1)


@pytest.mark.django_db(transaction=True)
def test_migration_merges_duplicated_subjects():
    executor = MigrationExecutor(connection)
    current = executor.loader.graph.leaf_nodes()
    try:
        apps = executor.migrate([PREVIOUS]).apps
        user = apps.get_model("users", "User").objects.create(username="subject")
        subject_model = apps.get_model("journal", "Subject")
        journal_model = apps.get_model("journal", "Journal")
        first, second = [
            subject_model.objects.create(creator_id=user.id, code=CODE)
            for _ in range(2)
        ]
        for _ in range(2):
            subject_model.objects.create(creator_id=user.id, code="")
        # um periódico com os dois repetidos e outro só com o que será apagado
        both, only_second = [
            journal_model.objects.create(creator_id=user.id) for _ in range(2)
        ]
        both.subject.add(first, second)
        only_second.subject.add(second)

        MigrationExecutor(connection).migrate(current)

        assert Subject.objects.get(code=CODE).pk == first.pk
        for journal in (both, only_second):
            subjects = Journal.objects.get(pk=journal.pk).subject.all()
            assert [item.pk for item in subjects] == [first.pk]
        assert Subject.objects.filter(code__isnull=True).count() == 2
    finally:
        MigrationExecutor(connection).migrate(current)
