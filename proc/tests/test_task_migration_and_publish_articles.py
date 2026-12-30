"""
Testes unitários das tasks Celery de migração e publicação de artigos
(seção ARTICLES de proc.tasks e a publicação avulsa de artigos).
"""
from unittest.mock import MagicMock, call, patch

from django.test import TestCase

from proc.tasks import (
    task_migrate_and_publish_articles,
    task_migrate_and_publish_articles_by_journal,
    task_migrate_and_publish_articles_by_issue,
    task_publish_issue_articles,
    task_sync_issue,
    task_publish_articles,
    task_publish_article,
)


def make_id_queryset(items):
    """Cria um MagicMock que se comporta como um QuerySet de ids (values_list)."""
    qs = MagicMock()
    qs.count.return_value = len(items)
    qs.__iter__.return_value = iter(items)
    # seleção das tarefas retomáveis (ver proc.resumable): só os ids
    qs.values_list.return_value = [item.id for item in items]
    return qs


class TaskMigrateAndPublishArticlesTest(TestCase):
    """Testes para task_migrate_and_publish_articles."""

    @patch("proc.task_helpers.JournalProc")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_schedules_task_by_journal_for_each_journal_group(
        self, mock_task_tracker, mock_article_proc, mock_by_journal, mock_journal_proc
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (1, "abc"): {"issue_proc_id_list": {10, 11}, "issue_folder": None},
        }
        # acrônimo da coleção do JournalProc
        mock_journal_proc.objects.filter.return_value.values_list.return_value = [
            (1, "scl"),
        ]

        task_migrate_and_publish_articles(
            journal_acron="abc",
            collection_acron="scl",
        )

        mock_by_journal.delay.assert_called_once()
        kwargs = mock_by_journal.delay.call_args.kwargs
        self.assertEqual(kwargs["journal_proc_id"], 1)
        self.assertEqual(kwargs["journal_acron"], "abc")
        self.assertEqual(kwargs["collection_acron"], "scl")
        self.assertIsInstance(kwargs["issue_proc_id_list"], list)
        self.assertEqual(sorted(kwargs["issue_proc_id_list"]), [10, 11])
        self.assertEqual(mock_tracker_instance.total_to_process, 1)
        mock_tracker_instance.finish.assert_called_once()

    @patch("proc.task_helpers.JournalProc")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_schedules_journals_with_the_same_acron_in_different_collections(
        self, mock_task_tracker, mock_article_proc, mock_by_journal, mock_journal_proc
    ):
        # periódicos de coleções diferentes com o mesmo acrônimo
        mock_task_tracker.create.return_value = MagicMock()
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (1, "abc"): {"issue_proc_id_list": {10}, "issue_folder": None},
            (2, "abc"): {"issue_proc_id_list": {20}, "issue_folder": None},
        }
        mock_journal_proc.objects.filter.return_value.values_list.return_value = [
            (1, "scl"),
            (2, "psi"),
        ]

        task_migrate_and_publish_articles(journal_acron="abc")

        scheduled = sorted(
            (
                item.kwargs["journal_proc_id"],
                item.kwargs["collection_acron"],
                item.kwargs["journal_acron"],
                item.kwargs["issue_proc_id_list"],
            )
            for item in mock_by_journal.delay.call_args_list
        )
        self.assertEqual(
            scheduled,
            [(1, "scl", "abc", [10]), (2, "psi", "abc", [20])],
        )

    @patch("proc.task_helpers.JournalProc")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_report_is_readable(
        self, mock_task_tracker, mock_article_proc, mock_by_journal, mock_journal_proc
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_article_proc.mark_to_reproc_item_which_sps_pkg_pid_v2_is_incorrect.return_value = {}
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (4277, "rsp"): {"issue_proc_id_list": {16201, 16203, 16196}, "issue_folder": None},
        }
        mock_journal_proc.objects.filter.return_value.values_list.return_value = [
            (4277, "scl"),
        ]

        task_migrate_and_publish_articles(collection_acron="scl")

        detail = mock_tracker_instance.finish.call_args.kwargs["detail"]
        self.assertEqual(detail["1_summary"]["total_issues_to_process"], 3)
        self.assertEqual(
            detail["3_steps"][0]["#1 Marked to reproc articles whose sps_pkg.pid_v2 is incorrect"]["total_marked_to_reproc"],
            0,
        )
        selected = detail["3_steps"][1]["#2 Selected journals and issues to process"]
        self.assertEqual(selected["total_journals"], 1)
        self.assertEqual(selected["total_issues"], 3)
        self.assertEqual(
            detail["5_data"],
            {"scheduled": {"4277": {
                "collection_acron": "scl",
                "journal_acron": "rsp",
                "issue_folder": None,
                "issue_proc_id_list": [16196, 16201, 16203],
            }}},
        )

    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_nothing_to_process_does_not_schedule_and_finishes(
        self, mock_task_tracker, mock_article_proc, mock_by_journal
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {}

        task_migrate_and_publish_articles()

        mock_by_journal.delay.assert_not_called()
        self.assertEqual(mock_tracker_instance.total_to_process, 0)
        mock_tracker_instance.finish.assert_called_once()

    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_exception_path_calls_finish_with_exception(
        self, mock_task_tracker, mock_article_proc, mock_by_journal
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_article_proc.get_journal_and_issue_proc_ids.side_effect = RuntimeError(
            "boom"
        )

        task_migrate_and_publish_articles()

        mock_by_journal.delay.assert_not_called()
        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)

    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_kwargs_use_journal_acron_from_grouped_dict_key(
        self, mock_task_tracker, mock_article_proc, mock_by_journal
    ):
        # journal_acron do dict agrupado prevalece sobre o parâmetro de filtro
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (2, "xyz"): {"issue_proc_id_list": {30}, "issue_folder": None},
        }

        task_migrate_and_publish_articles(
            journal_acron="filter-acron", collection_acron="scl"
        )

        kwargs = mock_by_journal.delay.call_args.kwargs
        self.assertEqual(kwargs["journal_acron"], "xyz")
        self.assertEqual(kwargs["journal_proc_id"], 2)
        self.assertEqual(kwargs["issue_proc_id_list"], [30])

    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_explicit_status_is_validated_and_forwarded(
        self, mock_task_tracker, mock_article_proc, mock_by_journal
    ):
        # status explícito: valores inválidos são descartados; o restante
        # seleciona periódicos/fascículos e é repassado à tarefa do periódico
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (2, "xyz"): {"issue_proc_id_list": {30}, "issue_folder": None},
        }

        task_migrate_and_publish_articles(
            collection_acron="scl", status=["BLOCKED", "INVALIDO"]
        )

        selection_kwargs = (
            mock_article_proc.get_journal_and_issue_proc_ids.call_args.kwargs
        )
        self.assertEqual(selection_kwargs["status_list"], ["BLOCKED"])
        self.assertEqual(mock_by_journal.delay.call_args.kwargs["status"], ["BLOCKED"])

    @patch("proc.tasks.task_migrate_and_publish_articles_by_journal")
    @patch("proc.task_helpers.ArticleProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_routine_status_is_todo_and_reproc(
        self, mock_task_tracker, mock_article_proc, mock_by_journal
    ):
        mock_article_proc.get_journal_and_issue_proc_ids.return_value = {
            (2, "xyz"): {"issue_proc_id_list": {30}, "issue_folder": None},
        }

        task_migrate_and_publish_articles(collection_acron="scl")

        selection_kwargs = (
            mock_article_proc.get_journal_and_issue_proc_ids.call_args.kwargs
        )
        self.assertCountEqual(selection_kwargs["status_list"], ["TODO", "REPROC"])
        self.assertCountEqual(
            mock_by_journal.delay.call_args.kwargs["status"], ["TODO", "REPROC"]
        )


class TaskMigrateAndPublishArticlesByJournalTest(TestCase):
    """Testes para task_migrate_and_publish_articles_by_journal."""

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("proc.tasks.task_fix_issue_articles")
    @patch("proc.tasks.get_api_data")
    @patch("proc.task_helpers.migration_controller")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.tasks.JournalProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_new_articles_issues_and_explicit_status_are_forwarded(
        self,
        mock_task_tracker,
        mock_journal_proc,
        mock_fix_pub_status,
        mock_migration_controller,
        mock_get_api_data,
        mock_fix_issue_articles,
        mock_by_issue,
        mock_get_total_status_data,
    ):
        # fascículo 12 tem artigos novos no acron.id; 10 foi selecionado
        # pelo status: ambos são agendados com o status pedido
        mock_get_total_status_data.return_value = {}
        mock_journal_proc.objects.get.return_value = MagicMock()
        mock_migration_controller.import_journal_acron_id_records.return_value = {
            "issue_proc_id_list": [12, 10],
        }

        task_migrate_and_publish_articles_by_journal(
            journal_proc_id=1,
            issue_proc_id_list=[10],
            status=["BLOCKED"],
        )

        scheduled = {
            c.kwargs["issue_proc_id"]: c.kwargs["status"]
            for c in mock_by_issue.delay.call_args_list
        }
        self.assertEqual(scheduled, {10: ["BLOCKED"], 12: ["BLOCKED"]})

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("proc.tasks.task_fix_issue_articles")
    @patch("proc.tasks.get_api_data")
    @patch("proc.task_helpers.migration_controller")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.tasks.JournalProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_happy_path(
        self,
        mock_task_tracker,
        mock_journal_proc,
        mock_fix_pub_status,
        mock_migration_controller,
        mock_get_api_data,
        mock_exclude_invalid,
        mock_by_issue,
        mock_get_total_status_data,
    ):
        # contadores começam em 0, como no TaskTracker
        mock_tracker_instance = MagicMock(total_to_process=0, total_processed=0)
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}

        mock_journal = MagicMock()
        mock_journal.collection = MagicMock()
        mock_journal_proc.objects.get.return_value = mock_journal

        mock_migration_controller.import_journal_acron_id_records.return_value = {
            "imported": 3
        }
        mock_get_api_data.side_effect = [{"qa": True}, {"public": True}]
        mock_exclude_invalid.return_value = {"excluded": 1}

        task_migrate_and_publish_articles_by_journal(
            journal_proc_id=1,
            issue_proc_id_list=[10, 11],
        )

        mock_fix_pub_status.assert_called_once_with(mock_journal.collection)
        mock_migration_controller.import_journal_acron_id_records.assert_called_once()
        self.assertEqual(mock_by_issue.delay.call_count, 2)
        for c in mock_by_issue.delay.call_args_list:
            self.assertEqual(
                c.kwargs["exclude_invalid_articles_response"], {"excluded": 1}
            )
            self.assertEqual(c.kwargs["qa_api_data"], {"qa": True})
            self.assertEqual(c.kwargs["public_api_data"], {"public": True})
        self.assertEqual(mock_tracker_instance.total_processed, 2)
        self.assertEqual(mock_tracker_instance.total_to_process, 2)
        mock_tracker_instance.finish.assert_called_once()

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("proc.tasks.task_fix_issue_articles")
    @patch("proc.tasks.get_api_data")
    @patch("proc.task_helpers.migration_controller")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.tasks.JournalProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_report_is_readable(
        self,
        mock_task_tracker,
        mock_journal_proc,
        mock_fix_pub_status,
        mock_migration_controller,
        mock_get_api_data,
        mock_fix_issue_articles,
        mock_by_issue,
        mock_get_total_status_data,
    ):
        # contadores começam em 0, como no TaskTracker
        mock_tracker_instance = MagicMock(total_to_process=0, total_processed=0)
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}
        mock_journal_proc.objects.get.return_value = MagicMock()
        stats = {
            "total_id_file_records": 287,
            "total_id_file_records_to_migrate": 132,
            "total_issues": 14,
        }
        mock_migration_controller.import_journal_acron_id_records.return_value = {
            "params": {"journal_acron": "rsp", "force_update": False},
            "source_path": "/bases-work/rsp/rsp.id",
            "journal_id_file_data": {
                "journal_id_file_last_updated": "2026-11-09T22:41:15",
                "id_file_record_last_updated": "2026-11-09T22:41:16",
                "issue_pids": ["0034-891020040002", "0034-891020220001"],
                "pending_issue_pids": ["0034-891020040002"],
                "stats": stats,
            },
            "stats": stats,
            "issue_proc_id_list": [16199],
            "exceptions": [],
        }
        mock_get_api_data.return_value = {}
        mock_fix_issue_articles.side_effect = [
            [], {"traceback": "Traceback (most recent call last):\nValueError: bad"}, [], [],
        ]

        task_migrate_and_publish_articles_by_journal(
            journal_proc_id=1,
            journal_acron="rsp",
            issue_proc_id_list=[16201, 16203, 16196],
        )

        detail = mock_tracker_instance.finish.call_args.kwargs["detail"]
        steps = {
            title.split(" ", 1)[1]: content
            for step in detail["3_steps"]
            for title, content in step.items()
        }
        imported = steps["Imported journal acron.id"]
        self.assertNotIn("params", imported)
        self.assertNotIn("issue_pids", imported)
        self.assertEqual(imported["total_id_file_records_to_migrate"], 132)
        self.assertEqual(imported["pending_issue_pids"], ["0034-891020040002"])
        self.assertEqual(imported["pending_issue_proc_id_list"], [16199])
        self.assertEqual(imported["total_exceptions"], 0)
        self.assertEqual(
            steps["Selected issues to process"],
            {"elapsed": steps["Selected issues to process"]["elapsed"],
             "total_issues": 4, "total_requested": 3, "total_pending_in_acron_id": 1},
        )
        self.assertEqual(
            steps["Scheduled task_migrate_and_publish_articles_by_issue"]["total_scheduled"], 4
        )
        self.assertEqual(
            detail["5_data"],
            {"scheduled_issue_proc_id_list": [16196, 16199, 16201, 16203]},
        )
        # falha de task_fix_issue_articles vai para 4_errors
        self.assertEqual(len(detail["4_errors"]), 1)
        self.assertEqual(
            detail["4_errors"][0]["item"],
            "task_fix_issue_articles issue_proc_id=16199",
        )
        self.assertEqual(detail["1_summary"]["result"], "completed with errors")

    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("tracker.execution.record.TaskTracker")
    def test_missing_journal_proc_id_raises_value_error_and_finishes_with_exception(
        self, mock_task_tracker, mock_by_issue
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance

        task_migrate_and_publish_articles_by_journal(journal_proc_id=None)

        mock_by_issue.delay.assert_not_called()
        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertIsInstance(finish_kwargs["exception"], ValueError)

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("proc.tasks.get_api_data")
    @patch("proc.task_helpers.migration_controller")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.tasks.JournalProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_exception_during_import_calls_finish_with_exception(
        self,
        mock_task_tracker,
        mock_journal_proc,
        mock_fix_pub_status,
        mock_migration_controller,
        mock_get_api_data,
        mock_by_issue,
        mock_get_total_status_data,
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}
        mock_journal_proc.objects.get.return_value = MagicMock()
        mock_migration_controller.import_journal_acron_id_records.side_effect = (
            RuntimeError("import failed")
        )

        task_migrate_and_publish_articles_by_journal(
            journal_proc_id=1, issue_proc_id_list=[]
        )

        mock_by_issue.delay.assert_not_called()
        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_migrate_and_publish_articles_by_issue")
    @patch("proc.tasks.task_fix_issue_articles")
    @patch("proc.tasks.get_api_data")
    @patch("proc.task_helpers.migration_controller")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.tasks.JournalProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_exclude_invalid_articles_response_flows_into_delay_kwargs_per_issue(
        self,
        mock_task_tracker,
        mock_journal_proc,
        mock_fix_pub_status,
        mock_migration_controller,
        mock_get_api_data,
        mock_exclude_invalid,
        mock_by_issue,
        mock_get_total_status_data,
    ):
        mock_get_total_status_data.return_value = {}
        mock_journal_proc.objects.get.return_value = MagicMock()
        mock_get_api_data.side_effect = [{"qa": True}, {"public": True}]
        mock_exclude_invalid.side_effect = [{"e": 1}, {"e": 2}]

        task_migrate_and_publish_articles_by_journal(
            journal_proc_id=1,
            issue_proc_id_list=[10, 20],
            username="user1",
            user_id=None,
        )

        common_kwargs = dict(
            username="user1",
            user_id=None,
            public_api_data={"public": True},
            delete_article_which_is_duplicated=False,
            delete_article_which_sps_pkg_is_missing=False,
            delete_sps_pkg_which_is_duplicated=False,
            delete_sps_pkg_which_ppx_is_missing=False,
            delete_article_procs_which_sps_pkg_is_missing=False,
            delete_article_procs_which_is_duplicated=False,
        )
        mock_exclude_invalid.assert_has_calls(
            [
                call(issue_proc_id=10, **common_kwargs),
                call(issue_proc_id=20, **common_kwargs),
            ]
        )
        calls = mock_by_issue.delay.call_args_list
        self.assertEqual(calls[0].kwargs["issue_proc_id"], 10)
        self.assertEqual(calls[0].kwargs["exclude_invalid_articles_response"], {"e": 1})
        self.assertEqual(calls[1].kwargs["issue_proc_id"], 20)
        self.assertEqual(calls[1].kwargs["exclude_invalid_articles_response"], {"e": 2})


class TaskMigrateAndPublishArticlesByIssueTest(TestCase):
    """Testes para task_migrate_and_publish_articles_by_issue."""

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_happy_path_migrates_articles_and_schedules_publish(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}

        mock_issue = MagicMock()
        mock_issue.migrate_document_records.return_value = {"records": "ok"}
        mock_issue.migrate_document_files.return_value = {"files": "ok"}
        mock_issue.journal_proc_id = 99
        mock_issue.articleproc_set.count.return_value = 5
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            mock_issue
        )

        article1 = MagicMock(pid="pid-1")
        article2 = MagicMock(pid="pid-2")
        mock_qs = make_id_queryset([article1, article2])
        mock_article_proc.select_items.return_value = mock_qs

        task_migrate_and_publish_articles_by_issue(issue_proc_id=5)

        mock_issue.migrate_document_records.assert_called_once()
        args, kwargs = mock_issue.migrate_document_records.call_args
        self.assertEqual(args, (None, False))
        self.assertCountEqual(kwargs["status"], ["TODO", "REPROC"])
        mock_issue.migrate_document_files.assert_called_once_with(
            None, False, mock_migration_controller.migrate_issue_files
        )
        article1.migrate_article.assert_called_once_with(None, False)
        article2.migrate_article.assert_called_once_with(None, False)
        mock_publish_issue_articles.delay.assert_called_once()
        self.assertEqual(mock_tracker_instance.total_processed, 2)
        mock_tracker_instance.finish.assert_called_once()
        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertTrue(finish_kwargs["completed"])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_per_article_exception_continues_loop_and_still_schedules_publish(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}

        mock_issue = MagicMock()
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            mock_issue
        )

        article1 = MagicMock(pid="pid-1")
        article1.migrate_article.side_effect = RuntimeError("boom")
        article2 = MagicMock(pid="pid-2")
        mock_qs = make_id_queryset([article1, article2])
        mock_article_proc.select_items.return_value = mock_qs

        task_migrate_and_publish_articles_by_issue(issue_proc_id=5)

        self.assertEqual(mock_tracker_instance.total_processed, 1)
        mock_publish_issue_articles.delay.assert_called_once()
        mock_tracker_instance.finish.assert_called_once()
        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertFalse(finish_kwargs["completed"])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_kwargs_correctness_for_select_items_and_delay(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        mock_get_total_status_data.return_value = {}
        mock_issue = MagicMock()
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            mock_issue
        )
        mock_article_proc.select_items.return_value = make_id_queryset([])

        task_migrate_and_publish_articles_by_issue(
            user_id=None,
            username="u1",
            issue_proc_id=5,
            force_update=True,
        )

        mock_issue_proc.objects.select_related.assert_called_once_with(
            "collection", "journal_proc"
        )
        mock_article_proc.select_items.assert_called_once_with(
            issue_proc_id=5, status_list=None, include_id_list=[]
        )
        delay_kwargs = mock_publish_issue_articles.delay.call_args.kwargs
        self.assertEqual(delay_kwargs["user_id"], None)
        self.assertEqual(delay_kwargs["username"], "u1")
        self.assertEqual(delay_kwargs["issue_proc_id"], 5)
        self.assertTrue(delay_kwargs["force_update"])
        # confere explicitamente que o status passado ao filho é o já normalizado
        # (force_update=True -> PROGRESS_STATUS_FORCE_UPDATE)
        self.assertIn("REPROC", delay_kwargs["status"])
        self.assertIn("TODO", delay_kwargs["status"])
        self.assertIn("DONE", delay_kwargs["status"])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_migrates_only_articles_that_need_migration(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )
        to_migrate = MagicMock(id=1, pid="pid-1", migration_status="TODO")
        to_migrate.needs_migration.return_value = True
        # já migrado, com qa_ws_status/public_ws_status pendente
        to_publish = MagicMock(id=2, pid="pid-2", migration_status="DONE")
        to_publish.needs_migration.return_value = False
        # aguarda ação do usuário: nem migra, nem publica
        pending = MagicMock(id=3, pid="pid-3", migration_status="PENDING")
        pending.needs_migration.return_value = False
        mock_article_proc.select_items.return_value = make_id_queryset(
            [to_migrate, to_publish, pending]
        )

        task_migrate_and_publish_articles_by_issue(
            issue_proc_id=5, status=["TODO", "REPROC"]
        )

        to_migrate.migrate_article.assert_called_once_with(None, False)
        to_publish.migrate_article.assert_not_called()
        pending.migrate_article.assert_not_called()
        to_migrate.needs_migration.assert_called_once()
        self.assertCountEqual(
            to_migrate.needs_migration.call_args.args[0], ["TODO", "REPROC"]
        )
        delay_kwargs = mock_publish_issue_articles.delay.call_args.kwargs
        self.assertEqual(delay_kwargs["articleprocs_id_list"], [1, 2])
        self.assertEqual(delay_kwargs["migrated_articleprocs_id_list"], [1])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_reset_article_is_migrated_even_if_status_is_blocked(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        # retomada pedida com status=["BLOCKED"]: o registro foi relido e o
        # processo do artigo resetado (TODO)
        mock_get_total_status_data.return_value = {}
        issue_proc = MagicMock()
        issue_proc.migrate_document_records.return_value = {
            "reset_article_proc_ids": [1]
        }
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            issue_proc
        )
        reset = MagicMock(id=1, pid="pid-1", migration_status="TODO")
        reset.needs_migration.return_value = False
        blocked = MagicMock(id=2, pid="pid-2", migration_status="TODO")
        blocked.needs_migration.return_value = True
        mock_article_proc.select_items.return_value = make_id_queryset(
            [reset, blocked]
        )

        task_migrate_and_publish_articles_by_issue(
            issue_proc_id=5, status=["BLOCKED"]
        )

        issue_proc.migrate_document_records.assert_called_once_with(
            None, False, status=["BLOCKED"]
        )
        mock_article_proc.select_items.assert_called_once_with(
            issue_proc_id=5, status_list=["BLOCKED"], include_id_list=[1]
        )
        reset.migrate_article.assert_called_once_with(None, False)
        blocked.migrate_article.assert_called_once_with(None, False)
        delay_kwargs = mock_publish_issue_articles.delay.call_args.kwargs
        self.assertEqual(delay_kwargs["migrated_articleprocs_id_list"], [1, 2])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.migration_controller")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_failed_migration_is_not_published(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_migration_controller,
        mock_article_proc,
        mock_publish_issue_articles,
        mock_get_total_status_data,
    ):
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )
        article = MagicMock(id=1, pid="pid-1", migration_status="TODO")
        article.needs_migration.return_value = True
        article.migrate_article.return_value = None
        mock_article_proc.select_items.return_value = make_id_queryset([article])

        task_migrate_and_publish_articles_by_issue(issue_proc_id=5)

        delay_kwargs = mock_publish_issue_articles.delay.call_args.kwargs
        self.assertEqual(delay_kwargs["articleprocs_id_list"], [])
        self.assertEqual(delay_kwargs["migrated_articleprocs_id_list"], [])

    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_outer_exception_calls_finish_with_exception(
        self, mock_task_tracker, mock_issue_proc
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_issue_proc.objects.select_related.return_value.get.side_effect = (
            RuntimeError("not found")
        )

        task_migrate_and_publish_articles_by_issue(issue_proc_id=999)

        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)


class TaskPublishIssueArticlesTest(TestCase):
    """Testes para task_publish_issue_articles."""

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_happy_path_publishes_articles_and_schedules_sync(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        mock_fix_pub_status = mock_article_proc.fix_publication_status
        # contadores começam em 0, como no TaskTracker
        mock_tracker_instance = MagicMock(total_to_process=0, total_processed=0)
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_get_total_status_data.return_value = {}

        mock_issue = MagicMock()
        mock_issue.collection = MagicMock()
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            mock_issue
        )

        mock_article_proc.select_items_to_publish.return_value = [101, 102]

        website = MagicMock()
        website.id = 7
        website.purpose = "QA"
        website.get_data.return_value = {"post_data_url": "x"}
        mock_website_config.objects.filter.return_value = [website]

        task_publish_issue_articles(
            issue_proc_id=5,
            user_id=None,
            username=None,
            articleprocs_id_list=[101, 102],
            force_update=False,
        )

        mock_fix_pub_status.assert_called_once_with(mock_issue.collection)
        # collection_pid_v2 completado antes da seleção para publicação
        mock_article_proc.complete_relations.assert_called_once_with(
            None, issue_proc_id_list=[5]
        )
        steps = [
            name for name, _, _ in mock_article_proc.mock_calls
            if name in (
                "complete_relations", "select_items_to_publish"
            )
        ]
        self.assertEqual(
            steps, ["complete_relations", "select_items_to_publish"]
        )
        self.assertEqual(mock_publish_article.call_count, 2)
        called_ids = [
            c.kwargs["article_proc_id"] for c in mock_publish_article.call_args_list
        ]
        self.assertEqual(called_ids, [101, 102])
        first_kwargs = mock_publish_article.call_args_list[0].kwargs
        self.assertEqual(first_kwargs["website_id"], 7)
        self.assertEqual(first_kwargs["website_kind"], "QA")
        self.assertEqual(first_kwargs["api_data"], {"post_data_url": "x"})
        self.assertFalse(first_kwargs["force_update"])

        mock_task_sync_issue.delay.assert_called_once()
        sync_kwargs = mock_task_sync_issue.delay.call_args.kwargs
        self.assertEqual(sync_kwargs["website_kind"], "QA")
        self.assertEqual(sync_kwargs["issue_proc_id"], 5)
        self.assertEqual(sync_kwargs["api_data"], {"post_data_url": "x"})

        self.assertEqual(mock_tracker_instance.total_processed, 2)
        mock_tracker_instance.finish.assert_called_once()

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_zero_enabled_website_configs_publishes_nothing(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        mock_fix_pub_status = mock_article_proc.fix_publication_status
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )
        mock_website_config.objects.filter.return_value = []

        task_publish_issue_articles(issue_proc_id=5)

        mock_publish_article.assert_not_called()
        mock_task_sync_issue.delay.assert_not_called()

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_per_article_exception_continues_and_sync_still_scheduled(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        mock_fix_pub_status = mock_article_proc.fix_publication_status
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )

        mock_article_proc.select_items_to_publish.return_value = [101, 102]

        website = MagicMock(id=7, purpose="QA")
        website.get_data.return_value = {}
        mock_website_config.objects.filter.return_value = [website]
        mock_publish_article.side_effect = [RuntimeError("fail1"), None]

        task_publish_issue_articles(issue_proc_id=5, articleprocs_id_list=[101, 102])

        self.assertEqual(mock_publish_article.call_count, 2)
        mock_task_sync_issue.delay.assert_called_once()

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_multiple_website_configs_schedule_sync_once_each(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        mock_fix_pub_status = mock_article_proc.fix_publication_status
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )

        mock_article_proc.select_items_to_publish.side_effect = [[101], [201]]

        qa_website = MagicMock(id=1, purpose="QA")
        qa_website.get_data.return_value = {"kind": "qa"}
        public_website = MagicMock(id=2, purpose="PUBLIC")
        public_website.get_data.return_value = {"kind": "public"}
        # PUBLIC antes de QA na consulta: a tarefa publica primeiro no QA
        mock_website_config.objects.filter.return_value = [public_website, qa_website]

        task_publish_issue_articles(issue_proc_id=5, articleprocs_id_list=[101, 201])

        self.assertEqual(mock_task_sync_issue.delay.call_count, 2)
        website_kinds = [
            c.kwargs["website_kind"] for c in mock_task_sync_issue.delay.call_args_list
        ]
        self.assertEqual(website_kinds, ["QA", "PUBLIC"])
        self.assertEqual(mock_publish_article.call_count, 2)
        selected_kinds = [
            c.args[1] for c in mock_article_proc.select_items_to_publish.call_args_list
        ]
        self.assertEqual(selected_kinds, ["QA", "PUBLIC"])

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_without_articleprocs_id_list_considers_all_issue_articles(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        # publicação avulsa (task_publish_articles)
        mock_get_total_status_data.return_value = {}
        issue_proc = MagicMock()
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            issue_proc
        )
        mock_article_proc.select_items_to_publish.return_value = [101]
        website = MagicMock(id=7, purpose="QA")
        mock_website_config.objects.filter.return_value = [website]

        task_publish_issue_articles(issue_proc_id=5, status=["TODO"])

        mock_article_proc.objects.filter.assert_called_once_with(issue_proc=issue_proc)
        args, kwargs = mock_article_proc.select_items_to_publish.call_args
        self.assertEqual(args[0], mock_article_proc.objects.filter.return_value)
        self.assertEqual(args[2], ["TODO"])
        self.assertIsNone(kwargs["migrated_ids"])
        self.assertEqual(mock_publish_article.call_count, 1)

    @patch("proc.task_execution.get_total_status_data")
    @patch("proc.tasks.task_sync_issue")
    @patch("proc.tasks.task_publish_article")
    @patch("proc.tasks.WebSiteConfiguration")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_migrated_ids_are_forwarded_to_selection(
        self,
        mock_task_tracker,
        mock_issue_proc,
        mock_article_proc,
        mock_website_config,
        mock_publish_article,
        mock_task_sync_issue,
        mock_get_total_status_data,
    ):
        mock_get_total_status_data.return_value = {}
        mock_issue_proc.objects.select_related.return_value.get.return_value = (
            MagicMock()
        )
        mock_article_proc.select_items_to_publish.return_value = []
        mock_website_config.objects.filter.return_value = [
            MagicMock(id=7, purpose="QA")
        ]

        task_publish_issue_articles(
            issue_proc_id=5,
            articleprocs_id_list=[101, 102],
            migrated_articleprocs_id_list=[101],
        )

        mock_article_proc.objects.filter.assert_called_once_with(id__in=[101, 102])
        _, kwargs = mock_article_proc.select_items_to_publish.call_args
        self.assertEqual(kwargs["migrated_ids"], [101])

    @patch("proc.tasks.IssueProc")
    @patch("tracker.execution.record.TaskTracker")
    def test_outer_exception_calls_finish_with_exception(
        self, mock_task_tracker, mock_issue_proc
    ):
        mock_tracker_instance = MagicMock()
        mock_task_tracker.create.return_value = mock_tracker_instance
        mock_issue_proc.objects.select_related.return_value.get.side_effect = (
            RuntimeError("not found")
        )

        task_publish_issue_articles(issue_proc_id=999)

        finish_kwargs = mock_tracker_instance.finish.call_args.kwargs
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)


class TaskSyncIssueTest(TestCase):
    """Testes para task_sync_issue."""

    @patch("proc.tasks.sync_issue")
    @patch("proc.tasks.get_api_data")
    @patch("proc.tasks.IssueProc")
    def test_api_data_provided_skips_fetch(
        self, mock_issue_proc, mock_get_api_data, mock_sync_issue
    ):
        mock_issue = MagicMock()
        mock_event = MagicMock()
        mock_issue.start.return_value = mock_event
        mock_issue_proc.objects.get.return_value = mock_issue
        mock_sync_issue.return_value = {"synced": True}

        task_sync_issue(
            issue_proc_id=3, website_kind="QA", api_data={"already": "there"}
        )

        mock_get_api_data.assert_not_called()
        mock_sync_issue.assert_called_once_with(mock_issue, {"already": "there"})
        mock_event.finish.assert_called_once()
        finish_kwargs = mock_event.finish.call_args.kwargs
        self.assertTrue(finish_kwargs["completed"])
        self.assertEqual(finish_kwargs["detail"], {"synced": True})

    @patch("proc.tasks.sync_issue")
    @patch("proc.tasks.get_api_data")
    @patch("proc.tasks.IssueProc")
    def test_api_data_none_fetches_via_get_api_data(
        self, mock_issue_proc, mock_get_api_data, mock_sync_issue
    ):
        mock_issue = MagicMock()
        mock_issue.collection = MagicMock()
        mock_event = MagicMock()
        mock_issue.start.return_value = mock_event
        mock_issue_proc.objects.get.return_value = mock_issue
        mock_get_api_data.return_value = {"fetched": True}
        mock_sync_issue.return_value = {"synced": True}

        task_sync_issue(issue_proc_id=3, website_kind="PUBLIC", api_data=None)

        mock_get_api_data.assert_called_once_with(mock_issue.collection, "issue", "PUBLIC")
        mock_sync_issue.assert_called_once_with(mock_issue, {"fetched": True})

    @patch("proc.tasks.sync_issue")
    @patch("proc.tasks.get_api_data")
    @patch("proc.tasks.IssueProc")
    def test_exception_after_event_started_calls_event_finish(
        self, mock_issue_proc, mock_get_api_data, mock_sync_issue
    ):
        mock_issue = MagicMock()
        mock_event = MagicMock()
        mock_issue.start.return_value = mock_event
        mock_issue_proc.objects.get.return_value = mock_issue
        mock_sync_issue.side_effect = RuntimeError("sync failed")

        task_sync_issue(issue_proc_id=3, website_kind="QA", api_data={"x": 1})

        mock_event.finish.assert_called_once()
        finish_kwargs = mock_event.finish.call_args.kwargs
        self.assertFalse(finish_kwargs["completed"])
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.sync_issue")
    @patch("proc.tasks.get_api_data")
    @patch("proc.tasks.IssueProc")
    def test_fallback_to_unexpected_event_when_event_undefined(
        self,
        mock_issue_proc,
        mock_get_api_data,
        mock_sync_issue,
        mock_unexpected_event,
    ):
        mock_issue_proc.objects.get.side_effect = RuntimeError("db down")

        task_sync_issue(issue_proc_id=3, website_kind="QA")

        mock_sync_issue.assert_not_called()
        mock_unexpected_event.create.assert_called_once()
        create_kwargs = mock_unexpected_event.create.call_args.kwargs
        self.assertIsInstance(create_kwargs["e"], RuntimeError)
        self.assertEqual(create_kwargs["detail"]["issue_proc_id"], 3)


class TaskPublishArticlesTest(TestCase):
    """Testes para task_publish_articles."""

    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.task_helpers.IssueProc")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.task_helpers.Collection")
    def test_happy_path_schedules_publish_per_issue(
        self, mock_collection, mock_fix_pub_status, mock_issue_proc, mock_publish_issue_articles
    ):
        coll = MagicMock()
        mock_collection.objects.filter.return_value.iterator.return_value = iter(
            [coll]
        )

        issue1 = MagicMock(id=1)
        issue2 = MagicMock(id=2)
        mock_qs = make_id_queryset([issue1, issue2])
        mock_issue_proc.select_items.return_value = mock_qs

        task_publish_articles(collection_acron="scl", journal_acron="abc")

        mock_collection.objects.filter.assert_called_once_with(acron="scl")
        mock_fix_pub_status.assert_called_once_with(coll)
        mock_issue_proc.select_items.assert_called_once_with(
            collection_acron="scl",
            journal_acron="abc",
            issue_folder=None,
            publication_year=None,
            issue_proc_id=None,
        )
        self.assertEqual(mock_publish_issue_articles.delay.call_count, 2)
        ids = [
            c.kwargs["issue_proc_id"]
            for c in mock_publish_issue_articles.delay.call_args_list
        ]
        self.assertEqual(ids, [1, 2])
        first_kwargs = mock_publish_issue_articles.delay.call_args_list[0].kwargs
        self.assertIsNone(first_kwargs["status"])
        self.assertFalse(first_kwargs["force_update"])

    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.task_helpers.IssueProc")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.task_helpers.Collection")
    def test_fix_publication_status_called_per_collection_but_select_items_called_once(
        self, mock_collection, mock_fix_pub_status, mock_issue_proc, mock_publish_issue_articles
    ):
        coll1, coll2 = MagicMock(), MagicMock()
        mock_collection.objects.iterator.return_value = iter([coll1, coll2])
        mock_issue_proc.select_items.return_value = make_id_queryset([])

        task_publish_articles(collection_acron=None)

        self.assertEqual(mock_fix_pub_status.call_count, 2)
        mock_fix_pub_status.assert_has_calls([call(coll1), call(coll2)])
        mock_issue_proc.select_items.assert_called_once()
        mock_publish_issue_articles.delay.assert_not_called()

    @patch("proc.tasks.task_publish_issue_articles")
    @patch("proc.task_helpers.IssueProc")
    @patch("proc.tasks.ArticleProc.fix_publication_status")
    @patch("proc.task_helpers.Collection")
    def test_exception_interrupts_the_execution(
        self,
        mock_collection,
        mock_fix_pub_status,
        mock_issue_proc,
        mock_publish_issue_articles,
    ):
        from tracker.models import TaskTracker

        mock_collection.objects.filter.return_value.iterator.return_value = iter(
            [MagicMock()]
        )
        mock_issue_proc.select_items.side_effect = RuntimeError("boom")

        task_publish_articles(collection_acron="scl")

        mock_publish_issue_articles.delay.assert_not_called()
        tracker = TaskTracker.objects.get(name="proc.tasks.task_publish_articles")
        self.assertEqual(tracker.status, "interrupted")
        self.assertEqual(tracker.detail["exception_message"], "boom")


class TaskPublishArticleTest(TestCase):
    """Testes para task_publish_article."""

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.task_check_article_webpages")
    @patch("proc.tasks.ArticleProc")
    def test_published_true_schedules_check_article_webpages(
        self, mock_article_proc, mock_check_webpages, mock_unexpected_event
    ):
        mock_article = MagicMock()
        mock_article.id = 55
        mock_article_proc_instance = MagicMock()
        mock_article_proc_instance.collection.id = 3
        mock_article_proc_instance.article = mock_article
        mock_event = MagicMock()
        mock_article_proc_instance.start.return_value = mock_event
        mock_article_proc_instance.publish.return_value = {"completed": True}
        mock_article_proc.objects.get.return_value = mock_article_proc_instance

        task_publish_article(article_proc_id=42, website_kind="QA", api_data={"x": 1})

        mock_check_webpages.delay.assert_called_once()
        kwargs = mock_check_webpages.delay.call_args.kwargs
        self.assertEqual(kwargs["article_id"], 55)
        self.assertEqual(kwargs["collection_id"], 3)
        self.assertEqual(kwargs["article_proc_id"], 42)
        self.assertEqual(kwargs["website_kind"], "QA")
        mock_event.finish.assert_called_once()
        finish_kwargs = mock_event.finish.call_args.kwargs
        self.assertTrue(finish_kwargs["completed"])
        self.assertTrue(finish_kwargs["detail"]["published"])
        mock_unexpected_event.create.assert_not_called()

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.task_check_article_webpages")
    @patch("proc.tasks.ArticleProc")
    def test_published_false_does_not_schedule_check_article_webpages(
        self, mock_article_proc, mock_check_webpages, mock_unexpected_event
    ):
        mock_article_proc_instance = MagicMock()
        mock_event = MagicMock()
        mock_article_proc_instance.start.return_value = mock_event
        mock_article_proc_instance.publish.return_value = {"completed": False}
        mock_article_proc.objects.get.return_value = mock_article_proc_instance

        task_publish_article(article_proc_id=42, website_kind="QA")

        mock_check_webpages.delay.assert_not_called()
        mock_event.finish.assert_called_once()
        finish_kwargs = mock_event.finish.call_args.kwargs
        self.assertFalse(finish_kwargs["detail"]["published"])

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.task_check_article_webpages")
    @patch("proc.tasks.ArticleProc")
    def test_fallback_to_unexpected_event_when_article_proc_lookup_fails(
        self, mock_article_proc, mock_check_webpages, mock_unexpected_event
    ):
        mock_article_proc.objects.get.side_effect = RuntimeError("db down")

        task_publish_article(article_proc_id=42, website_kind="QA")

        mock_check_webpages.delay.assert_not_called()
        mock_unexpected_event.create.assert_called_once()
        create_kwargs = mock_unexpected_event.create.call_args.kwargs
        self.assertIsInstance(create_kwargs["e"], RuntimeError)
        self.assertIsNone(create_kwargs["detail"]["pid"])
        self.assertEqual(create_kwargs["detail"]["article_proc_id"], 42)

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.task_check_article_webpages")
    @patch("proc.tasks.ArticleProc")
    def test_fallback_when_event_exists_but_user_is_none(
        self, mock_article_proc, mock_check_webpages, mock_unexpected_event
    ):
        # sem user_id/username, _get_user retorna None: mesmo com event
        # criado, a condição `if event and user` é falsa e cai no fallback.
        mock_article_proc_instance = MagicMock()
        mock_event = MagicMock()
        mock_article_proc_instance.start.return_value = mock_event
        mock_article_proc_instance.publish.side_effect = RuntimeError("publish failed")
        mock_article_proc_instance.pid = "S1234-56782020000100001"
        mock_article_proc.objects.get.return_value = mock_article_proc_instance

        task_publish_article(article_proc_id=42, website_kind="QA")

        mock_check_webpages.delay.assert_not_called()
        mock_event.finish.assert_not_called()
        mock_unexpected_event.create.assert_called_once()
        create_kwargs = mock_unexpected_event.create.call_args.kwargs
        self.assertEqual(create_kwargs["detail"]["pid"], "S1234-56782020000100001")

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.task_check_article_webpages")
    @patch("proc.tasks.ArticleProc")
    @patch("proc.tasks.get_user")
    def test_event_finish_called_with_exception_when_user_present(
        self, mock_get_user, mock_article_proc, mock_check_webpages, mock_unexpected_event
    ):
        mock_user = MagicMock()
        mock_get_user.return_value = mock_user

        mock_article_proc_instance = MagicMock()
        mock_event = MagicMock()
        mock_article_proc_instance.start.return_value = mock_event
        mock_article_proc_instance.publish.side_effect = RuntimeError("publish failed")
        mock_article_proc.objects.get.return_value = mock_article_proc_instance

        task_publish_article(user_id=1, article_proc_id=42, website_kind="QA")

        mock_event.finish.assert_called_once()
        finish_args = mock_event.finish.call_args.args
        finish_kwargs = mock_event.finish.call_args.kwargs
        self.assertEqual(finish_args[0], mock_user)
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)
        mock_unexpected_event.create.assert_not_called()
        mock_check_webpages.delay.assert_not_called()
