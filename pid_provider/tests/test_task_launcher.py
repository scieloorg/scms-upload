import inspect
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from collection.models import Collection
from pid_provider.task_launcher import UNITE_RECORDS
from tracker.launcher.registry import SIGNATURE_ONLY_PARAMS, get_task

User = get_user_model()


class UniteRecordsLauncherTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(
            username="admin", email="a@example.com", password="x"
        )
        Collection.get_or_create(acron="psi", name="PSI", user=self.user)
        self.client.force_login(self.user)
        self.url = reverse("task_launcher:run", args=[UNITE_RECORDS.key])

    def test_form_matches_the_task_signature(self):
        self.assertIs(get_task(UNITE_RECORDS.key), UNITE_RECORDS)
        params = inspect.signature(UNITE_RECORDS.task.run).parameters
        self.assertEqual(
            set(UNITE_RECORDS.field_names), set(params) - set(SIGNATURE_ONLY_PARAMS)
        )
        self.assertEqual(UNITE_RECORDS.tracker_names, (UNITE_RECORDS.task.name,))

    def test_simulation_is_checked_by_default(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"]["simulate"].value())

    def test_submit_schedules_the_task(self):
        for data, simulate in (({"simulate": "on"}, True), ({}, False)):
            with self.subTest(simulate=simulate), patch.object(
                UNITE_RECORDS.task, "delay"
            ) as mock_delay:
                self.client.post(self.url, {"collection_acron": "psi", **data})
                kwargs = mock_delay.call_args.kwargs
                self.assertEqual(kwargs["simulate"], simulate)
                self.assertEqual(kwargs["collection_acron"], "psi")
