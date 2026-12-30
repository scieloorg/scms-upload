from unittest.mock import MagicMock, patch

from pid_provider import record_union
from pid_provider.models import OtherPid, PidProviderXML
from pid_provider.tasks import task_unite_records_of_same_article
from pid_provider.tests.test_record_union import OTHER_CONTENT, RecordUnionTestBase
from tracker.models import TaskTracker


class UniteRecordsTaskTest(RecordUnionTestBase):
    def setUp(self):
        super().setUp()
        self.register_scl()
        self.psi_item = self.register_psi()

    def run_task(self, **kwargs):
        task_unite_records_of_same_article(
            user_id=self.user.id,
            collection_acron="psi",
            journal_acron="psicousp",
            **kwargs,
        )
        return TaskTracker.objects.order_by("-id").first()

    def test_simulation_is_the_default(self):
        tracker = self.run_task()

        self.assertEqual(PidProviderXML.objects.count(), 2)
        summary = tracker.detail["1_summary"]
        self.assertTrue(summary["simulate"])
        self.assertEqual(summary["outcomes"], {record_union.UNITED: 1})
        self.assertEqual(tracker.item, "psi/psicousp")
        self.assertEqual(tracker.total_processed, 1)

    def test_union_and_repetition(self):
        tracker = self.run_task(simulate=False)
        self.assertEqual(PidProviderXML.objects.count(), 1)
        self.assertEqual(
            tracker.detail["1_summary"]["outcomes"], {record_union.UNITED: 1}
        )

        tracker = self.run_task(simulate=False)
        self.assertEqual(tracker.total_to_process, 0)
        self.assertEqual(OtherPid.objects.count(), 1)

    def test_continuation_keeps_the_totals_and_processes_only_the_pending(self):
        with patch("pid_provider.tasks.select_ids") as mock_select_ids:
            tracker = self.run_task(
                simulate=False,
                checkpoint={
                    "pending": [self.psi_item.id],
                    "totals": {record_union.NO_PAIR: 3},
                },
            )
        mock_select_ids.assert_not_called()
        self.assertEqual(
            tracker.detail["1_summary"]["outcomes"],
            {record_union.NO_PAIR: 3, record_union.UNITED: 1},
        )

    def test_error_in_a_record_does_not_interrupt_the_others(self):
        other = self.register_psi(
            pid_v2="S1678-51772008000300003", replacements=OTHER_CONTENT
        )
        national_item = record_union.get_national_item(self.psi_item)
        fail_first = MagicMock(side_effect=[RuntimeError("failure"), national_item])
        with patch.object(record_union, "get_national_item", fail_first), patch(
            "pid_provider.tasks.select_ids",
            return_value=[other.id, self.psi_item.id],
        ):
            tracker = self.run_task(simulate=False)

        self.assertEqual(tracker.detail["1_summary"]["total_errors"], 1)
        self.assertEqual(
            tracker.detail["1_summary"]["outcomes"], {record_union.UNITED: 1}
        )
