"""
Testes da retomada aplicada às tarefas de proc (ver
tracker.execution.resumable e tracker/tests/test_resumable.py).
"""

from unittest.mock import MagicMock, patch

from celery.exceptions import SoftTimeLimitExceeded
from django.test import TestCase, override_settings

import proc.tasks as tasks
from tracker import choices as tracker_choices
from tracker.models import TaskTracker


# seleção simulada: coleção 1, com QA 10 e 11 e PUBLIC 10 pendentes
PENDING_ISSUE_PROC_IDS = {"QA": [10, 11], "PUBLIC": [10]}


def fake_items_to_publish(website_kind, **kwargs):
    return MagicMock(
        values_list=MagicMock(return_value=PENDING_ISSUE_PROC_IDS[website_kind])
    )


def fake_get_api_data(collection, content_type, website_kind):
    return {"kind": website_kind}


@override_settings(RESUMABLE_TASK_MAX_CONTINUATIONS=5)
@patch.object(tasks.task_publish_issues, "apply_async")
@patch.object(tasks.task_publish_issue, "apply_async")
@patch("proc.task_helpers.get_api_data", side_effect=fake_get_api_data)
@patch("proc.task_helpers.get_collections")
class TaskPublishIssuesResumptionTest(TestCase):
    """A retomada aplicada numa tarefa pai (task_publish_issues)."""

    PENDING = [[1, "QA", 10], [1, "QA", 11], [1, "PUBLIC", 10]]

    def _setup(self, select, getter):
        select.return_value = [MagicMock(id=1)]
        issue_proc = patch("proc.tasks.IssueProc").start()
        self.addCleanup(patch.stopall)
        issue_proc.items_to_publish.side_effect = fake_items_to_publish
        # a continuação só tem o id da coleção
        patch("proc.task_helpers.Collection").start()

    def _tracker(self):
        return TaskTracker.objects.get(name="proc.tasks.task_publish_issues")

    def test_stops_by_time_budget_and_schedules_the_continuation(
        self, select, getter, publish_issue, continuation
    ):
        self._setup(select, getter)
        with patch("tracker.execution.resumable.time_budget", return_value=-1):
            tasks.task_publish_issues(collection_acron="scl", force_update=True)

        publish_issue.assert_not_called()
        continuation.assert_called_once()
        kwargs = continuation.call_args.kwargs["kwargs"]
        self.assertEqual(kwargs["checkpoint"], {"pending": self.PENDING})
        self.assertEqual(kwargs["collection_acron"], "scl")
        self.assertTrue(kwargs["force_update"])
        tracker = self._tracker()
        self.assertEqual(tracker.status, tracker_choices.TASK_TRACK_STATUS_CONTINUED)
        self.assertEqual(kwargs["parent_execution_id"], tracker.id)

    def test_continuation_skips_the_selection_and_only_does_what_is_pending(
        self, select, getter, publish_issue, continuation
    ):
        self._setup(select, getter)
        parent = TaskTracker.create(name="proc.tasks.task_publish_issues", item="scl")

        tasks.task_publish_issues(
            collection_acron="scl",
            checkpoint={"pending": [[1, "PUBLIC", 10]]},
            parent_execution_id=parent.id,
        )

        select.assert_not_called()
        publish_issue.assert_called_once()
        sent = publish_issue.call_args.kwargs["kwargs"]
        self.assertEqual((sent["website_kind"], sent["issue_proc_id"]), ("PUBLIC", 10))
        continuation.assert_not_called()
        tracker = TaskTracker.objects.get(parent=parent)
        self.assertEqual(tracker.continuation_number, 1)
        self.assertEqual(tracker.status, tracker_choices.TASK_TRACK_STATUS_FINISHED)

    def test_soft_time_limit_continues_from_the_item_in_progress(
        self, select, getter, publish_issue, continuation
    ):
        self._setup(select, getter)
        publish_issue.side_effect = [None, SoftTimeLimitExceeded()]

        tasks.task_publish_issues(collection_acron="scl")

        kwargs = continuation.call_args.kwargs["kwargs"]
        self.assertEqual(kwargs["checkpoint"], {"pending": self.PENDING[1:]})
        progress = self._tracker().progress
        self.assertEqual(progress["stopped_by"], "soft_time_limit")
        self.assertEqual(progress["done_in_this_execution"], 1)

    def test_continuation_refused_without_progress_interrupts(
        self, select, getter, publish_issue, continuation
    ):
        self._setup(select, getter)
        parent = TaskTracker.create(name="proc.tasks.task_publish_issues", item="scl")

        with patch("tracker.execution.resumable.time_budget", return_value=-1):
            tasks.task_publish_issues(
                collection_acron="scl",
                checkpoint={"pending": [[1, "QA", 10]]},
                parent_execution_id=parent.id,
            )

        continuation.assert_not_called()
        tracker = TaskTracker.objects.get(parent=parent)
        self.assertEqual(tracker.status, tracker_choices.TASK_TRACK_STATUS_INTERRUPTED)
        self.assertIn("NotProgressingError", tracker.detail["exception_type"])
        self.assertEqual(
            tracker.progress["checkpoint"], {"pending": [[1, "QA", 10]]}
        )

    def test_continuation_refused_after_the_maximum_interrupts(
        self, select, getter, publish_issue, continuation
    ):
        self._setup(select, getter)
        parent = TaskTracker.create(name="proc.tasks.task_publish_issues", item="scl")
        parent.continuation_number = 4  # esta execução será a 5ª continuação
        parent.save()
        publish_issue.side_effect = [None, SoftTimeLimitExceeded()]

        tasks.task_publish_issues(
            collection_acron="scl",
            checkpoint={"pending": [list(item) for item in self.PENDING]},
            parent_execution_id=parent.id,
        )

        continuation.assert_not_called()
        tracker = TaskTracker.objects.get(parent=parent)
        self.assertEqual(tracker.continuation_number, 5)
        self.assertEqual(tracker.status, tracker_choices.TASK_TRACK_STATUS_INTERRUPTED)
        self.assertIn("MaxContinuationsError", tracker.detail["exception_type"])


@patch("proc.task_execution.get_total_status_data", return_value={})
@patch("proc.tasks.task_sync_issue")
@patch("proc.tasks.task_publish_article")
@patch("proc.tasks.WebSiteConfiguration")
@patch("proc.tasks.ArticleProc")
@patch("proc.tasks.IssueProc")
@patch.object(tasks.task_publish_issue_articles, "apply_async")
class TaskPublishIssueArticlesResumptionTest(TestCase):
    """Retomada com o website em curso (QA) e o seguinte (PUBLIC)."""

    def _setup(self, issue_proc, article_proc, website_config):
        issue = MagicMock()
        issue_proc.objects.select_related.return_value.get.return_value = issue
        qa = MagicMock(id=7, purpose="QA")
        qa.get_data.return_value = {"site": "qa"}
        public = MagicMock(id=8, purpose="PUBLIC")
        public.get_data.return_value = {"site": "public"}
        website_config.objects.filter.return_value = [qa, public]
        article_proc.select_items_to_publish.return_value = [201]
        return issue

    def test_resumes_the_current_website_then_selects_the_next(
        self,
        continuation,
        issue_proc,
        article_proc,
        website_config,
        publish_article,
        sync_issue,
        status_data,
    ):
        self._setup(issue_proc, article_proc, website_config)

        tasks.task_publish_issue_articles(
            issue_proc_id=5,
            checkpoint={"website_id": 7, "pending": [102, 103], "done_website_ids": []},
        )

        # sem refazer a preparação
        article_proc.fix_publication_status.assert_not_called()
        article_proc.complete_relations.assert_not_called()
        published = [
            (c.kwargs["website_kind"], c.kwargs["article_proc_id"])
            for c in publish_article.call_args_list
        ]
        self.assertEqual(published, [("QA", 102), ("QA", 103), ("PUBLIC", 201)])
        # PUBLIC selecionado só na vez dele
        article_proc.select_items_to_publish.assert_called_once()
        self.assertEqual(
            [c.kwargs["website_kind"] for c in sync_issue.delay.call_args_list],
            ["QA", "PUBLIC"],
        )
        continuation.assert_not_called()

    def test_stop_in_the_middle_of_a_website_does_not_sync_it_yet(
        self,
        continuation,
        issue_proc,
        article_proc,
        website_config,
        publish_article,
        sync_issue,
        status_data,
    ):
        self._setup(issue_proc, article_proc, website_config)
        article_proc.select_items_to_publish.return_value = [101, 102, 103]
        publish_article.side_effect = [None, SoftTimeLimitExceeded()]

        tasks.task_publish_issue_articles(issue_proc_id=5)

        sync_issue.delay.assert_not_called()
        checkpoint = continuation.call_args.kwargs["kwargs"]["checkpoint"]
        self.assertEqual(
            checkpoint,
            {"website_id": 7, "pending": [102, 103], "done_website_ids": []},
        )
