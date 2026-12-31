from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from pid_provider.models import PidProviderConfig, PidProviderXML, PidV3Elimination
from pid_provider.tasks import task_send_pid_v3_eliminations_to_core
from tracker.models import TaskTracker

CORE_POST = "pid_provider.client.post_data"
API = "https://core.example/api/v2/pid"
DONE = {"record_status": "eliminated"}

User = get_user_model()


class CoreEliminationTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="admin", password="x")
        config = PidProviderConfig.get_or_create(creator=self.user)
        config.pid_provider_api_post_xml = f"{API}/pid_provider/"
        config.pid_provider_api_get_token = "https://core.example/api/v2/auth/token/"
        config.api_username = "upload"
        config.api_password = "x"
        config.save()
        for v3 in ("A", "B"):
            PidV3Elimination.record(self.user, PidProviderXML(v3=v3), {})

    def run_task(self, *responses):
        """``responses`` do Core; a do token é incluída antes da primeira."""
        with patch(
            CORE_POST, side_effect=[{"access": "token"}, *responses]
        ) as mock_core:
            task_send_pid_v3_eliminations_to_core(user_id=self.user.id)
        return TaskTracker.objects.latest("created"), mock_core

    def get_status(self):
        return dict(PidV3Elimination.objects.values_list("pid_v3", "core_status"))

    def test_command_is_sent_for_each_pid_v3(self):
        tracker, mock_core = self.run_task(DONE, {"record_status": "not_found"})

        request = mock_core.call_args_list[1]
        self.assertEqual(request.args[0], f"{API}/eliminate_pid_v3/")
        self.assertEqual(request.kwargs["data"], {"pid_v3": "A"})
        self.assertEqual(self.get_status(), {"A": "eliminated", "B": "not_found"})
        self.assertEqual(tracker.total_processed, 2)
        # os confirmados não são enviados de novo
        _, mock_core = self.run_task()
        mock_core.assert_not_called()

    def test_token_is_renewed(self):
        expired = {"code": "token_not_valid", "status_code": 401}
        _, mock_core = self.run_task(expired, {"access": "new"}, DONE, DONE)
        self.assertEqual(
            mock_core.call_args.kwargs["headers"], {"Authorization": "Bearer new"}
        )
        self.assertEqual(self.get_status(), {"A": "eliminated", "B": "eliminated"})

    def test_error_in_one_does_not_stop_the_others_and_is_sent_again(self):
        tracker, _ = self.run_task({"status_code": 400, "detail": "why"}, DONE)
        self.assertEqual(self.get_status(), {"A": "failed", "B": "eliminated"})
        self.assertIn("why", str(tracker.detail["4_errors"]))
        self.assertEqual(
            PidV3Elimination.objects.get(pid_v3="A").core_response["detail"], "why"
        )

        self.run_task(DONE)
        self.assertEqual(self.get_status(), {"A": "eliminated", "B": "eliminated"})

    def test_does_not_insist_if_core_is_unavailable(self):
        for failure in (
            ConnectionError("no answer"),
            {"status_code": 403, "detail": "no permission"},
            {"status_code": 404, "detail": "old version"},
        ):
            with self.subTest(failure=failure):
                tracker, mock_core = self.run_task(failure)
                self.assertEqual(self.get_status(), {"A": "failed", "B": "pending"})
                self.assertEqual(tracker.detail["1_summary"]["total_errors"], 1)
                # token e o primeiro comando
                self.assertEqual(mock_core.call_count, 2)

    def test_commands_are_kept_if_core_is_not_configured(self):
        PidProviderConfig.objects.all().delete()
        tracker, mock_core = self.run_task()
        mock_core.assert_not_called()
        self.assertEqual(self.get_status(), {"A": "pending", "B": "pending"})
        self.assertIn("Core is not configured", str(tracker.detail["3_steps"]))

    def test_record_without_pid_v3_is_not_sent(self):
        PidV3Elimination.objects.all().delete()
        PidV3Elimination.record(self.user, PidProviderXML(), {})
        _, mock_core = self.run_task()
        mock_core.assert_not_called()
