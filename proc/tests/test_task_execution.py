"""
Testes de ``proc.task_execution.ProcTaskExecution``: o registro da execução
com a distribuição de status de journal, issue e article.
"""

from unittest.mock import patch

from django.test import TestCase

from proc.task_execution import ProcTaskExecution
from tracker.tests.test_execution import _contents, _new_task_exec, _titles


class ProcTaskExecutionUpdateTotalStatusTest(TestCase):
    """Testes para ProcTaskExecution.update_total_status."""

    @patch("proc.task_execution.get_total_status_data")
    @patch("tracker.execution.record.TaskTracker")
    def test_first_call_records_full_status_then_only_changes(
        self, mock_tracker_cls, mock_get_total_status_data
    ):
        task_exec, mock_tracker = _new_task_exec(
            mock_tracker_cls, execution_class=ProcTaskExecution
        )
        task_exec.journal_proc_id = 42

        mock_get_total_status_data.return_value = {
            "journal": [{"total": 1, "status": {"migration_status": "DONE"}}],
            "article": [{"migration_status": "TODO", "qa_ws_status": "TODO", "total": 10}],
        }
        task_exec.update_total_status("Start", issue_proc_id=7)
        mock_get_total_status_data.assert_called_once_with(42, 7)

        mock_get_total_status_data.return_value = {
            "journal": [{"total": 1, "status": {"migration_status": "DONE"}}],
            "article": [
                {"migration_status": "TODO", "qa_ws_status": "TODO", "total": 1},
                {"migration_status": "DONE", "qa_ws_status": "TODO", "total": 9},
            ],
        }
        task_exec.update_total_status("Migrated", issue_proc_id=7)
        task_exec.update_total_status("Nothing", issue_proc_id=7)

        self.assertEqual(_titles(task_exec), ["Start", "Migrated", "Nothing"])
        start, migrated, nothing = _contents(task_exec)
        self.assertEqual(
            start,
            {"status": {
                "journal": {"migration=DONE": 1},
                "article": {"migration=TODO | qa_ws=TODO": 10},
            }},
        )
        self.assertEqual(
            migrated,
            {"status_changes": {"article": {
                "migration=TODO | qa_ws=TODO": "10 -> 1",
                "migration=DONE | qa_ws=TODO": "0 -> 9",
            }}},
        )
        self.assertEqual(nothing, {"status_changes": "no changes"})

        task_exec.finish()
        summary = mock_tracker.finish.call_args.kwargs["detail"]["1_summary"]
        self.assertEqual(
            summary["status"]["1_before"],
            {
                "journal": {"migration=DONE": 1},
                "article": {"migration=TODO | qa_ws=TODO": 10},
            },
        )
        self.assertEqual(
            summary["status"]["2_after"],
            {
                "journal": {"migration=DONE": 1},
                "article": {
                    "migration=TODO | qa_ws=TODO": 1,
                    "migration=DONE | qa_ws=TODO": 9,
                },
            },
        )
        self.assertEqual(
            summary["status"]["3_changes"],
            {"article": {
                "migration=TODO | qa_ws=TODO": "10 -> 1",
                "migration=DONE | qa_ws=TODO": "0 -> 9",
            }},
        )

    @patch("proc.task_execution.get_total_status_data")
    @patch("tracker.execution.record.TaskTracker")
    def test_summary_status_no_changes_when_only_start(
        self, mock_tracker_cls, mock_get_total_status_data
    ):
        task_exec, mock_tracker = _new_task_exec(
            mock_tracker_cls, execution_class=ProcTaskExecution
        )
        mock_get_total_status_data.return_value = {
            "article": [{"migration_status": "DONE", "total": 3}],
        }
        task_exec.update_total_status("Start")

        task_exec.finish()

        status = mock_tracker.finish.call_args.kwargs["detail"]["1_summary"]["status"]
        self.assertEqual(status["1_before"], {"article": {"migration=DONE": 3}})
        self.assertEqual(status["2_after"], {"article": {"migration=DONE": 3}})
        self.assertEqual(status["3_changes"], "no changes")
