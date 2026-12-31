from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from pid_provider.models import PidProviderXML, PidV3Elimination
from pid_provider.task_launcher import SEND_ELIMINATIONS

User = get_user_model()
URL = "wagtailsnippets_pid_provider_pidv3elimination"


class PidV3EliminationAdminTest(TestCase):
    """A auditoria pode ser consultada, mas não alterada, nem por superusuário."""

    def setUp(self):
        user = User.objects.create_superuser(username="admin", password="x")
        self.audit = PidV3Elimination.record(user, PidProviderXML(v3="WRONG"), {})
        self.client.force_login(user)

    def test_can_be_consulted(self):
        for name, args in (("list", []), ("inspect", [self.audit.pk])):
            with self.subTest(view=name):
                response = self.client.get(reverse(f"{URL}:{name}", args=args))
                self.assertContains(response, "WRONG")

    def test_cannot_be_changed(self):
        pk = self.audit.pk
        bulk_delete = reverse(
            "wagtail_bulk_action", args=["pid_provider", "pidv3elimination", "delete"]
        )
        for url in (
            reverse(f"{URL}:add"),
            reverse(f"{URL}:edit", args=[pk]),
            reverse(f"{URL}:delete", args=[pk]),
            f"{bulk_delete}?id={pk}",
        ):
            with self.subTest(url=url):
                self.client.post(url)
                self.assertEqual(PidV3Elimination.objects.get().pid_v3, "WRONG")

    def test_only_superuser_can_consult(self):
        self.client.force_login(User.objects.create_user(username="other"))
        response = self.client.get(reverse(f"{URL}:list"))
        self.assertEqual(response.status_code, 302)

    def test_command_can_be_sent_again_from_the_interface(self):
        url = reverse("task_launcher:run", args=[SEND_ELIMINATIONS.key])
        self.assertEqual(self.client.get(url).status_code, 200)
        with patch.object(SEND_ELIMINATIONS.task, "apply_async") as mock_run:
            self.client.post(url)
        mock_run.assert_called_once()
