"""
Testes unitários das tasks Celery de fascículos (ISSUES) em proc/tasks.py:

- task_migrate_and_publish_issues
- task_migrate_and_publish_issues_by_collection
- task_migrate_and_publish_issue
- task_publish_issues
- task_publish_issue

Todas as dependências externas (models, TaskTracker, funções de
proc.controller/migration.controller/publication.api) são mockadas, evitando
qualquer acesso real ao banco de dados ou a um broker Celery. A exceção é
MigrateIssueFailureTest, que verifica no banco de dados o registro das falhas.
"""

from unittest.mock import MagicMock, patch

from celery.exceptions import SoftTimeLimitExceeded
from django.contrib.auth import get_user_model
from django.test import TestCase

import proc.tasks as tasks
from collection.models import Collection
from migration.models import MigratedIssue
from proc.models import BaseProc, IssueProc, IssueProcResult
from tracker import choices as tracker_choices
from tracker.models import UnexpectedEvent


def _make_task_tracker_mock(mock_task_tracker_cls):
    """Cria um TaskTracker mockado com os atributos usados por TaskExecution."""
    mock_task_tracker = MagicMock()
    mock_task_tracker.total_to_process = 0
    mock_task_tracker.total_processed = 0
    mock_task_tracker_cls.create.return_value = mock_task_tracker
    return mock_task_tracker


def _make_queryset_mock(items):
    """Cria um MagicMock que se comporta como um queryset com count()/iteração."""
    qs = MagicMock()
    qs.count.return_value = len(items)
    qs.__iter__.return_value = iter(items)
    # seleção das tarefas retomáveis: só os ids
    qs.values_list.return_value = [item.id for item in items]
    return qs


class TaskMigrateAndPublishIssuesTest(TestCase):
    """Testes para task_migrate_and_publish_issues (ponto de entrada de migração de fascículos)."""

    @patch.object(tasks.task_migrate_and_publish_issues_by_collection, "delay")
    @patch("proc.tasks.get_collections")
    def test_schedules_task_for_each_collection_with_overridden_collection_acron(
        self, mock_get_collections, mock_delay
    ):
        collection_scl = MagicMock(acron="scl")
        collection_arg = MagicMock(acron="arg")
        mock_get_collections.return_value = [collection_scl, collection_arg]

        tasks.task_migrate_and_publish_issues(
            user_id=None,
            username=None,
            collection_acron=None,
            journal_acron="abc",
            publication_year="2020",
            issue_folder="v1n1",
            status=None,
            force_update=True,
            force_migrate_document_records=False,
        )

        self.assertEqual(mock_delay.call_count, 2)
        first_kwargs = mock_delay.call_args_list[0].kwargs
        second_kwargs = mock_delay.call_args_list[1].kwargs
        self.assertEqual(first_kwargs["collection_acron"], "scl")
        self.assertEqual(second_kwargs["collection_acron"], "arg")
        self.assertEqual(first_kwargs["journal_acron"], "abc")
        self.assertEqual(first_kwargs["publication_year"], "2020")
        self.assertEqual(first_kwargs["issue_folder"], "v1n1")
        self.assertTrue(first_kwargs["force_update"])
        self.assertFalse(first_kwargs["force_migrate_document_records"])

    @patch.object(tasks.task_migrate_and_publish_issues_by_collection, "delay")
    @patch("proc.tasks.get_collections")
    def test_no_collections_schedules_nothing(self, mock_get_collections, mock_delay):
        mock_get_collections.return_value = []

        tasks.task_migrate_and_publish_issues(collection_acron="non-existent")

        mock_delay.assert_not_called()

    @patch("proc.tasks.UnexpectedEvent")
    @patch.object(tasks.task_migrate_and_publish_issues_by_collection, "delay")
    @patch("proc.tasks.get_collections")
    def test_exception_is_captured_by_unexpected_event(
        self, mock_get_collections, mock_delay, mock_unexpected_event
    ):
        mock_get_collections.side_effect = RuntimeError("boom")

        tasks.task_migrate_and_publish_issues(collection_acron="scl")

        mock_delay.assert_not_called()
        mock_unexpected_event.create.assert_called_once()
        call_kwargs = mock_unexpected_event.create.call_args.kwargs
        self.assertEqual(
            call_kwargs["action"], "proc.tasks.task_migrate_and_publish_issues"
        )
        self.assertIsInstance(call_kwargs["e"], RuntimeError)


def _issue_proc_mock(id, migration_status="DONE", qa_ws_status="TODO", public_ws_status="TODO"):
    return MagicMock(
        id=id,
        migration_status=migration_status,
        qa_ws_status=qa_ws_status,
        public_ws_status=public_ws_status,
    )


def _migrate_with_success(user, issue_proc, force_update):
    """Simula migrate_issue bem-sucedida."""
    issue_proc.migration_status = "DONE"
    issue_proc.qa_ws_status = "TODO"
    issue_proc.public_ws_status = "TODO"


def _migrate_with_failure(user, issue_proc, force_update):
    """Simula migrate_issue malsucedida: registra a falha e não lança exceção."""
    issue_proc.migration_status = "BLOCKED"


@patch.object(tasks.task_migrate_and_publish_issue, "apply_async")
@patch("proc.tasks.get_api_data")
@patch("proc.task_helpers.IssueProc")
@patch("proc.task_helpers.create_or_update_migrated_issue")
@patch("proc.tasks.Collection")
@patch("proc.task_helpers.migration_controller")
@patch("tracker.execution.record.TaskTracker")
class TaskMigrateAndPublishIssuesByCollectionTest(TestCase):
    """Testes para task_migrate_and_publish_issues_by_collection (seleção e agendamento de uma tarefa por fascículo)."""

    def test_schedules_one_task_for_each_selected_issue(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        mock_issue_proc_cls.select_items_to_process.return_value = {2, 1}
        mock_get_api_data.side_effect = [{"qa": True}, {"public": True}]

        with patch("proc.tasks.migrate_issue") as mock_migrate_issue:
            tasks.task_migrate_and_publish_issues_by_collection(
                user_id=None,
                username=None,
                collection_acron="scl",
                journal_acron="abc",
                status=["BLOCKED"],
                force_update=True,
            )

        mock_collection = mock_collection_cls.objects.get.return_value
        mock_collection_cls.objects.get.assert_called_once_with(acron="scl")
        mock_create_or_update_migrated_issue.assert_called_once_with(
            None,
            mock_collection,
            mock_migration_controller.get_classic_website.return_value,
            True,
        )
        mock_issue_proc_cls.fix_publication_status.assert_called_once_with(
            mock_collection
        )
        # a migração cabe à tarefa de cada fascículo
        mock_migrate_issue.assert_not_called()
        self.assertEqual(
            [call.kwargs["kwargs"] for call in mock_apply_async.call_args_list],
            [
                {
                    "user_id": None,
                    "username": None,
                    "issue_proc_id": issue_proc_id,
                    "force_update": True,
                    "qa_api_data": {"qa": True},
                    "public_api_data": {"public": True},
                    "status": ["BLOCKED"],
                }
                for issue_proc_id in (1, 2)
            ],
        )
        self.assertEqual(mock_task_tracker.total_to_process, 2)
        self.assertEqual(mock_task_tracker.total_processed, 2)
        self.assertTrue(mock_task_tracker.finish.call_args.kwargs["completed"])

    def test_filters_and_status_are_used_in_selection(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        _make_task_tracker_mock(mock_task_tracker_cls)
        mock_issue_proc_cls.select_items_to_process.return_value = set()

        tasks.task_migrate_and_publish_issues_by_collection(
            collection_acron="scl",
            journal_acron="abc",
            issue_folder="v1n1",
            publication_year="2020",
            status=["BLOCKED", "TODO"],
        )

        args, kwargs = mock_issue_proc_cls.select_items_to_process.call_args
        self.assertEqual(set(args[1]), {"BLOCKED", "TODO"})
        self.assertEqual(
            kwargs["params"],
            {
                "journal_proc__acron": "abc",
                "issue_folder": "v1n1",
                "issue__publication_year": "2020",
            },
        )

    def test_no_items_short_circuits_without_scheduling(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        mock_issue_proc_cls.select_items_to_process.return_value = set()

        tasks.task_migrate_and_publish_issues_by_collection(collection_acron="scl")

        # rodam ANTES da checagem de "nada a processar"
        mock_create_or_update_migrated_issue.assert_called_once()
        mock_issue_proc_cls.fix_publication_status.assert_called_once()

        mock_get_api_data.assert_not_called()
        mock_apply_async.assert_not_called()
        mock_task_tracker.finish.assert_called_once()

    def test_incomplete_reading_is_registered_and_issues_are_scheduled(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        mock_create_or_update_migrated_issue.return_value = False
        mock_issue_proc_cls.select_items_to_process.return_value = {1, 2}

        tasks.task_migrate_and_publish_issues_by_collection(collection_acron="scl")

        self.assertEqual(mock_apply_async.call_count, 2)
        finish_kwargs = mock_task_tracker.finish.call_args.kwargs
        self.assertFalse(finish_kwargs["completed"])
        self.assertIn(
            "Incomplete reading of issue.id",
            finish_kwargs["detail"]["4_errors"][0]["message"],
        )

    def test_soft_time_limit_schedules_continuation_with_pending_issues(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        mock_issue_proc_cls.select_items_to_process.return_value = {1, 2, 3}
        mock_apply_async.side_effect = [None, SoftTimeLimitExceeded()]

        mock_task_tracker.id = 5
        mock_task_tracker.continuation_number = 0

        with patch.object(
            tasks.task_migrate_and_publish_issues_by_collection, "apply_async"
        ) as mock_continuation:
            mock_continuation.return_value.id = "task-id"
            tasks.task_migrate_and_publish_issues_by_collection(
                collection_acron="scl"
            )

        self.assertEqual(mock_apply_async.call_count, 2)
        self.assertEqual(mock_task_tracker.total_processed, 1)
        continuation_kwargs = mock_continuation.call_args.kwargs["kwargs"]
        self.assertEqual(continuation_kwargs["checkpoint"], {"pending": [2, 3]})
        self.assertEqual(continuation_kwargs["parent_execution_id"], 5)
        self.assertTrue(mock_task_tracker.finish.call_args.kwargs["continued"])

    def test_continuation_schedules_only_pending_issues(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        _make_task_tracker_mock(mock_task_tracker_cls)

        tasks.task_migrate_and_publish_issues_by_collection(
            collection_acron="scl", checkpoint={"pending": [2, 3]}
        )

        mock_create_or_update_migrated_issue.assert_not_called()
        mock_issue_proc_cls.select_items_to_process.assert_not_called()
        self.assertEqual(
            [
                call.kwargs["kwargs"]["issue_proc_id"]
                for call in mock_apply_async.call_args_list
            ],
            [2, 3],
        )

    def test_outer_exception_is_captured_by_task_exec_finish(
        self,
        mock_task_tracker_cls,
        mock_migration_controller,
        mock_collection_cls,
        mock_create_or_update_migrated_issue,
        mock_issue_proc_cls,
        mock_get_api_data,
        mock_apply_async,
    ):
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        mock_migration_controller.get_classic_website.side_effect = RuntimeError(
            "classic website unreachable"
        )

        tasks.task_migrate_and_publish_issues_by_collection(collection_acron="scl")

        mock_create_or_update_migrated_issue.assert_not_called()
        mock_apply_async.assert_not_called()
        mock_task_tracker.finish.assert_called_once()
        finish_kwargs = mock_task_tracker.finish.call_args.kwargs
        self.assertFalse(finish_kwargs["completed"])
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)


class TaskMigrateAndPublishIssueTest(TestCase):
    """Testes para task_migrate_and_publish_issue (migração de um fascículo e agendamento da publicação)."""

    def setUp(self):
        self.mock_issue_proc_cls = self._patch("proc.tasks.IssueProc")
        self.mock_issue_proc_cls.get_status_to_publish.side_effect = (
            BaseProc.get_status_to_publish
        )
        self.mock_migrate_issue = self._patch("proc.tasks.migrate_issue")
        self.mock_migrate_issue.side_effect = _migrate_with_success
        self.mock_unexpected_event = self._patch("proc.tasks.UnexpectedEvent")
        self.mock_publish = self._patch("proc.tasks.task_publish_issue.apply_async")

    def _patch(self, target):
        patcher = patch(target)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _run(self, issue_proc, **kwargs):
        self.mock_issue_proc_cls.objects.get.return_value = issue_proc
        params = {
            "issue_proc_id": issue_proc.id,
            "qa_api_data": {"qa": True},
            "public_api_data": {"public": True},
        }
        params.update(kwargs)
        return tasks.task_migrate_and_publish_issue(**params)

    @property
    def published(self):
        return [
            call.kwargs["kwargs"]["website_kind"]
            for call in self.mock_publish.call_args_list
        ]

    def test_migrates_and_schedules_publication_on_qa_and_public(self):
        issue_proc = _issue_proc_mock(7, migration_status="TODO")

        result = self._run(issue_proc, force_update=True)

        self.assertTrue(result)
        self.mock_issue_proc_cls.objects.get.assert_called_once_with(pk=7)
        self.mock_migrate_issue.assert_called_once_with(None, issue_proc, True)
        self.assertEqual(
            [call.kwargs["kwargs"] for call in self.mock_publish.call_args_list],
            [
                {
                    "user_id": None,
                    "username": None,
                    "website_kind": website_kind,
                    "issue_proc_id": 7,
                    "api_data": api_data,
                    "force_update": True,
                }
                for website_kind, api_data in (
                    ("QA", {"qa": True}),
                    ("PUBLIC", {"public": True}),
                )
            ],
        )

    def test_migrated_now_is_published_with_resulting_status(self):
        issue_proc = _issue_proc_mock(
            1, migration_status="BLOCKED", qa_ws_status="DONE", public_ws_status="DONE"
        )
        self._run(issue_proc, status=["BLOCKED"])
        self.mock_migrate_issue.assert_called_once_with(None, issue_proc, False)
        self.assertEqual(self.published, ["QA", "PUBLIC"])

    def test_publication_only_item_is_published_only_with_requested_status(self):
        issue_proc = _issue_proc_mock(
            1, qa_ws_status="TODO", public_ws_status="BLOCKED"
        )
        self._run(issue_proc, status=["BLOCKED"])
        self.mock_migrate_issue.assert_not_called()
        self.assertEqual(self.published, ["PUBLIC"])

    def test_item_already_migrated_when_executed_is_not_migrated_again(self):
        # selecionado como TODO, mas já DONE quando a tarefa é executada
        issue_proc = _issue_proc_mock(1, qa_ws_status="DONE", public_ws_status="DONE")
        self.assertTrue(self._run(issue_proc))
        self.mock_migrate_issue.assert_not_called()
        self.assertEqual(self.published, [])

    def test_website_without_api_data_or_with_error_is_skipped(self):
        self._run(
            _issue_proc_mock(1),
            qa_api_data=None,
            public_api_data={"error": "unreachable"},
        )
        self.assertEqual(self.published, [])

    def test_failed_migration_is_not_published(self):
        self.mock_migrate_issue.side_effect = _migrate_with_failure
        self.assertFalse(self._run(_issue_proc_mock(1, migration_status="TODO")))
        self.assertEqual(self.published, [])

    def test_missing_journal_proc_is_registered_and_not_published(self):
        issue_proc = _issue_proc_mock(1)
        issue_proc.journal_proc = None
        self.assertFalse(self._run(issue_proc))
        self.assertEqual(self.published, [])
        event = self.mock_unexpected_event.create.call_args.kwargs
        self.assertIn("missing journal_proc", str(event["e"]))

    def test_failure_to_schedule_publication_is_registered(self):
        self.mock_publish.side_effect = RuntimeError("broker down")
        self.assertFalse(self._run(_issue_proc_mock(5)))
        event = self.mock_unexpected_event.create.call_args.kwargs
        self.assertEqual(
            event["action"], "proc.tasks.task_migrate_and_publish_issue"
        )
        self.assertEqual(event["detail"]["issue_proc_id"], 5)

    def test_issue_proc_not_found_is_registered(self):
        self.mock_issue_proc_cls.objects.get.side_effect = IssueProc.DoesNotExist()
        self.assertFalse(tasks.task_migrate_and_publish_issue(issue_proc_id=9))
        event = self.mock_unexpected_event.create.call_args.kwargs
        self.assertEqual(event["item"], "9")


class MigrateIssueFailureTest(TestCase):
    """A falha na migração, inclusive por limite de tempo, fica registrada no IssueProc."""

    def setUp(self):
        self.user = get_user_model().objects.create(username="u")
        collection = Collection.objects.create(acron="scl", creator=self.user)
        self.issue_proc = IssueProc.objects.create(
            collection=collection,
            pid="0034-891020240001",
            creator=self.user,
            migrated_data=MigratedIssue.objects.create(
                collection=collection,
                pid="0034-891020240001",
                content_type="issue",
                creator=self.user,
            ),
        )

    def _assert_failure_is_registered(self, exception):
        with patch(
            "proc.source_classic_website.controller.create_or_update_issue",
            side_effect=exception,
        ), patch.object(tasks.task_publish_issue, "apply_async") as mock_publish:
            result = tasks.task_migrate_and_publish_issue(
                user_id=self.user.id,
                issue_proc_id=self.issue_proc.id,
                qa_api_data={"qa": True},
            )

        self.assertFalse(result)
        mock_publish.assert_not_called()
        self.issue_proc.refresh_from_db()
        self.assertEqual(
            self.issue_proc.migration_status, tracker_choices.PROGRESS_STATUS_BLOCKED
        )
        # o primeiro evento malsucedido é a causa no relatório de problemas
        failed = (
            IssueProcResult.objects.filter(proc=self.issue_proc, completed=False)
            .order_by("created")
            .first()
        )
        self.assertIn(type(exception).__name__, failed.detail["exception_type"])
        self.assertFalse(UnexpectedEvent.objects.exists())

    def test_exception(self):
        self._assert_failure_is_registered(ValueError("Missing JournalProc.journal"))

    def test_soft_time_limit_exceeded(self):
        self._assert_failure_is_registered(SoftTimeLimitExceeded())


class TaskPublishIssuesTest(TestCase):
    """Testes para task_publish_issues (agendamento de publicação de fascículos pendentes nos sites QA/PUBLIC)."""

    @patch.object(tasks.task_publish_issue, "apply_async")
    @patch("proc.tasks.IssueProc")
    @patch("proc.task_helpers.get_api_data")
    @patch("proc.task_helpers.get_collections")
    @patch("tracker.execution.record.TaskTracker")
    def test_schedules_publish_issue_for_qa_and_public_per_collection(
        self,
        mock_task_tracker_cls,
        mock_get_collections,
        mock_get_api_data,
        mock_issue_proc_cls,
        mock_apply_async,
    ):
        mock_fix_publication_status = mock_issue_proc_cls.fix_publication_status
        _make_task_tracker_mock(mock_task_tracker_cls)
        collection = MagicMock()
        mock_get_collections.return_value = [collection]

        mock_get_api_data.side_effect = [
            {"qa": True},  # QA
            {"public": True},  # PUBLIC
        ]

        issue_proc_qa = MagicMock(id=10)
        issue_proc_public = MagicMock(id=20)
        mock_issue_proc_cls.items_to_publish.side_effect = [
            _make_queryset_mock([issue_proc_qa]),
            _make_queryset_mock([issue_proc_public]),
        ]

        tasks.task_publish_issues(collection_acron="scl", force_update=True)

        mock_fix_publication_status.assert_called_once_with(collection)
        self.assertEqual(mock_apply_async.call_count, 2)
        kwargs_list = [c.kwargs["kwargs"] for c in mock_apply_async.call_args_list]

        self.assertEqual(kwargs_list[0]["website_kind"], "QA")
        self.assertEqual(kwargs_list[0]["issue_proc_id"], 10)
        self.assertEqual(kwargs_list[0]["api_data"]["qa"], True)
        self.assertTrue(kwargs_list[0]["force_update"])

        self.assertEqual(kwargs_list[1]["website_kind"], "PUBLIC")
        self.assertEqual(kwargs_list[1]["issue_proc_id"], 20)
        self.assertEqual(kwargs_list[1]["api_data"]["public"], True)

    @patch.object(tasks.task_publish_issue, "apply_async")
    @patch("proc.tasks.IssueProc")
    @patch("proc.task_helpers.get_api_data")
    @patch("proc.task_helpers.get_collections")
    @patch("tracker.execution.record.TaskTracker")
    def test_skips_website_kind_when_api_data_missing_or_has_error(
        self,
        mock_task_tracker_cls,
        mock_get_collections,
        mock_get_api_data,
        mock_issue_proc_cls,
        mock_apply_async,
    ):
        mock_fix_publication_status = mock_issue_proc_cls.fix_publication_status
        collection = MagicMock()
        mock_get_collections.return_value = [collection]
        # QA sem dados (falsy), PUBLIC com erro reportado pela API
        mock_get_api_data.side_effect = [None, {"error": "unreachable"}]

        tasks.task_publish_issues(collection_acron="scl")

        mock_issue_proc_cls.items_to_publish.assert_not_called()
        mock_apply_async.assert_not_called()
        # a execução é registrada (uma só), sem itens
        mock_task_tracker_cls.create.assert_called_once()

    @patch.object(tasks.task_publish_issue, "apply_async")
    @patch("proc.tasks.IssueProc")
    @patch("proc.task_helpers.get_api_data")
    @patch("proc.task_helpers.get_collections")
    @patch("tracker.execution.record.TaskTracker")
    def test_exception_scheduling_one_item_does_not_stop_others(
        self,
        mock_task_tracker_cls,
        mock_get_collections,
        mock_get_api_data,
        mock_issue_proc_cls,
        mock_apply_async,
    ):
        mock_fix_publication_status = mock_issue_proc_cls.fix_publication_status
        mock_task_tracker = _make_task_tracker_mock(mock_task_tracker_cls)
        collection = MagicMock()
        mock_get_collections.return_value = [collection]
        # QA com dados válidos; PUBLIC sem dados (para simplificar o cenário
        # a um único par collection x website_kind)
        mock_get_api_data.side_effect = [{"qa": True}, None]

        issue_proc_1 = MagicMock(id=1, migration_status="DONE")
        issue_proc_2 = MagicMock(id=2, migration_status="DONE")
        mock_issue_proc_cls.items_to_publish.return_value = _make_queryset_mock(
            [issue_proc_1, issue_proc_2]
        )

        mock_apply_async.side_effect = [RuntimeError("broker down"), None]

        tasks.task_publish_issues(collection_acron="scl")

        self.assertEqual(mock_apply_async.call_count, 2)
        # apenas o segundo item (que não levantou exceção) é contabilizado
        # como processado; a exceção do primeiro é registrada via
        # task_exec.add_exception, sem interromper o loop.
        self.assertEqual(mock_task_tracker.total_processed, 1)


class TaskPublishIssueTest(TestCase):
    """Testes para task_publish_issue (publicação de um único fascículo via API)."""

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.publish_issue")
    @patch("proc.tasks.IssueProc")
    def test_happy_path_publishes_and_finishes_event(
        self, mock_issue_proc_cls, mock_publish_issue, mock_unexpected_event
    ):
        issue_proc = MagicMock()
        event = MagicMock()
        issue_proc.start.return_value = event
        mock_issue_proc_cls.objects.get.return_value = issue_proc

        tasks.task_publish_issue(
            user_id=None,
            username=None,
            website_kind="QA",
            issue_proc_id=99,
            api_data={"foo": "bar"},
            force_update=True,
        )

        mock_issue_proc_cls.objects.get.assert_called_once_with(pk=99)
        issue_proc.start.assert_called_once_with(None, "proc.tasks.publish_issue")
        issue_proc.publish.assert_called_once_with(
            None,
            mock_publish_issue,
            content_type="issue",
            website_kind="QA",
            api_data={"foo": "bar"},
            force_update=True,
        )
        event.finish.assert_called_once_with(user=None, completed=True)
        mock_unexpected_event.create.assert_not_called()

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.publish_issue")
    @patch("proc.tasks.IssueProc")
    def test_publish_failure_is_captured_by_event_finish(
        self, mock_issue_proc_cls, mock_publish_issue, mock_unexpected_event
    ):
        issue_proc = MagicMock()
        event = MagicMock()
        issue_proc.start.return_value = event
        issue_proc.publish.side_effect = RuntimeError("api down")
        mock_issue_proc_cls.objects.get.return_value = issue_proc

        tasks.task_publish_issue(
            user_id=None,
            username=None,
            website_kind="PUBLIC",
            issue_proc_id=5,
            api_data={},
            force_update=False,
        )

        event.finish.assert_called_once()
        finish_kwargs = event.finish.call_args.kwargs
        self.assertEqual(finish_kwargs["user"], None)
        self.assertFalse(finish_kwargs["completed"])
        self.assertIsInstance(finish_kwargs["exception"], RuntimeError)
        mock_unexpected_event.create.assert_not_called()

    @patch("proc.tasks.UnexpectedEvent")
    @patch("proc.tasks.publish_issue")
    @patch("proc.tasks.IssueProc")
    def test_start_failure_falls_back_to_unexpected_event(
        self, mock_issue_proc_cls, mock_publish_issue, mock_unexpected_event
    ):
        # issue_proc.start() falha antes que "event" seja atribuído, portanto
        # o bloco except interno (event.finish) também falha (NameError) e
        # o fallback UnexpectedEvent.create deve ser usado.
        issue_proc = MagicMock()
        issue_proc.start.side_effect = RuntimeError("cannot start operation")
        mock_issue_proc_cls.objects.get.return_value = issue_proc

        tasks.task_publish_issue(
            user_id=None,
            username=None,
            website_kind="QA",
            issue_proc_id=7,
            api_data={},
            force_update=False,
        )

        issue_proc.publish.assert_not_called()
        mock_unexpected_event.create.assert_called_once()
        call_kwargs = mock_unexpected_event.create.call_args.kwargs
        self.assertEqual(call_kwargs["item"], "7")
        self.assertEqual(call_kwargs["action"], "proc.tasks.publish_issue")
        self.assertIsInstance(call_kwargs["e"], RuntimeError)
        self.assertEqual(call_kwargs["detail"]["issue_proc_id"], 7)
        self.assertEqual(call_kwargs["detail"]["website_kind"], "QA")
