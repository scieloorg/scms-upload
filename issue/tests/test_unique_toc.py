from unittest.mock import patch

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase

from issue.models import TOC, Issue

User = get_user_model()

PREVIOUS = ("issue", "0005_alter_tocsection_group")


class UniqueTOCTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="toc")
        self.issue = Issue.objects.create(creator=self.user, volume="17", number="2")

    def test_one_toc_per_issue(self):
        TOC.objects.create(creator=self.user, issue=self.issue)
        with self.assertRaises(IntegrityError), transaction.atomic():
            TOC.objects.create(creator=self.user, issue=self.issue)

    def test_uses_toc_created_by_concurrent_task(self):
        """O TOC é criado por outra tarefa entre a consulta e a criação."""
        toc = TOC.objects.create(creator=self.user, issue=self.issue)
        with patch.object(TOC, "get", side_effect=[TOC.DoesNotExist, toc]):
            found = TOC.create_or_update(self.user, self.issue, ordered=True)
        self.assertEqual(found, toc)
        self.assertEqual(TOC.objects.filter(issue=self.issue).count(), 1)


@pytest.mark.django_db(transaction=True)
def test_migration_merges_duplicated_tocs():
    executor = MigrationExecutor(connection)
    current = executor.loader.graph.leaf_nodes()
    try:
        apps = executor.migrate([PREVIOUS]).apps
        user = apps.get_model("users", "User").objects.create(username="toc")
        issue = apps.get_model("issue", "Issue").objects.create(creator_id=user.id)
        journal_section = apps.get_model("journal", "JournalSection")
        toc_model = apps.get_model("issue", "TOC")
        toc_section = apps.get_model("issue", "TocSection")
        sections = [
            journal_section.objects.create(creator_id=user.id, text=text)
            for text in ("Artigos", "Editorial")
        ]
        first = toc_model.objects.create(creator_id=user.id, issue_id=issue.id)
        second = toc_model.objects.create(
            creator_id=user.id, issue_id=issue.id, ordered=True
        )
        orphans = [toc_model.objects.create(creator_id=user.id) for _ in range(2)]
        for toc, section in (
            (first, sections[0]),
            (second, sections[0]),
            (second, sections[1]),
        ):
            toc_section.objects.create(
                creator_id=user.id, toc_id=toc.id, group="G", section_id=section.id
            )

        MigrationExecutor(connection).migrate(current)

        toc = TOC.objects.get(issue_id=issue.id)
        assert toc.pk == first.pk
        assert toc.ordered
        assert sorted(
            toc.issue_sections.values_list("section__text", flat=True)
        ) == ["Artigos", "Editorial"]
        # TOC sem fascículo não é repetido
        assert TOC.objects.filter(pk__in=[item.pk for item in orphans]).count() == 2
    finally:
        MigrationExecutor(connection).migrate(current)
