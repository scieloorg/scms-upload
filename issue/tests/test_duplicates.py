from django.contrib.auth import get_user_model
from django.test import TestCase

from collection.models import Collection
from issue import duplicates
from issue.models import TOC, Issue
from journal.models import Journal
from proc.models import IssueProc


class IssueDuplicatesTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="dup")
        self.journal = Journal.objects.create(creator=self.user)
        self.collection = Collection.get_or_create(
            acron="scl", name="SciELO Brasil", user=self.user
        )

    def _issue(self, **kwargs):
        params = dict(
            creator=self.user,
            journal=self.journal,
            volume="10",
            number="1",
            supplement=None,
            publication_year="2024",
        )
        params.update(kwargs)
        return Issue.objects.create(**params)

    def test_get_duplicates_and_group_most_recent_first(self):
        older = self._issue()
        newer = self._issue()
        self._issue(number="2")

        groups = list(duplicates.get_duplicates(Issue, self.journal))

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["count"], 2)
        self.assertEqual(
            list(duplicates.get_group(Issue, groups[0])), [newer, older]
        )

    def test_merge_issue_into_moves_relations_and_deletes_duplicated(self):
        keep = self._issue()
        duplicated = self._issue()
        toc = TOC.create(self.user, duplicated, ordered=False)
        issue_proc = IssueProc.objects.create(
            creator=self.user,
            collection=self.collection,
            issue=duplicated,
            pid="1234-567820240001",
        )

        duplicates.merge_issue_into(Issue, keep, duplicated)

        toc.refresh_from_db()
        issue_proc.refresh_from_db()
        self.assertEqual(toc.issue, keep)
        self.assertEqual(issue_proc.issue, keep)
        self.assertFalse(Issue.objects.filter(pk=duplicated.pk).exists())
