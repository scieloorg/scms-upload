from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from collection.models import Collection
from pid_provider.models import CollectionPidV2, PidProviderXML

User = get_user_model()
DELAY = "pid_provider.bulk_actions.eliminate.task_eliminate_pid_provider_xml.delay"
LIST_URL = "wagtailsnippets_pid_provider_pidproviderxml:list"


class PidProviderXMLAdminTestBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="admin", password="x")
        self.client.force_login(self.user)
        self.pusp = self.create_record(
            "PUSP", "0103-6564-pusp-20-03-481", volume="20", number="3"
        )
        self.rsp = self.create_record(
            "RSP", "0034-8910-rsp-38-02-24", volume="38", number="2"
        )

    def create_record(self, v3, pkg_name, **kwargs):
        return PidProviderXML.objects.create(
            v3=v3, v2=f"v2-{v3}", pkg_name=pkg_name, creator=self.user, **kwargs
        )


class ListingFiltersTest(PidProviderXMLAdminTestBase):
    def get_listed(self, **params):
        response = self.client.get(reverse(LIST_URL), params)
        self.assertEqual(response.status_code, 200)
        return [item.v3 for item in response.context["object_list"]]

    def test_filters(self):
        collection = Collection.objects.create(acron="psi", creator=self.user)
        psi = self.create_record("PSI", "other", issn_print="1678-5177")
        CollectionPidV2.objects.create(
            pid_provider_xml=psi,
            collection=collection,
            journal_acron="psicousp",
            pid_v2="S1678-51772009",
            creator=self.user,
        )
        for params, expected in (
            ({"journal_acron": "pusp"}, ["PUSP"]),
            ({"journal_acron": "PSICOUSP"}, ["PSI"]),
            # não confunde com parte do acrônimo
            ({"journal_acron": "usp"}, []),
            ({"volume": "20", "number": "3"}, ["PUSP"]),
            ({"volume": "20", "number": "2"}, []),
            ({"pkg_name": "481 pusp"}, ["PUSP"]),
            ({"issn": "1678-5177"}, ["PSI"]),
            ({"pid_v2": "51772009"}, ["PSI"]),
            ({"pid_v2": "v2-RSP"}, ["RSP"]),
            ({"q": "rsp-38"}, ["RSP"]),
        ):
            with self.subTest(params=params):
                self.assertEqual(self.get_listed(**params), expected)


class EliminateBulkActionTest(PidProviderXMLAdminTestBase):
    def get_url(self, *ids):
        url = reverse(
            "wagtail_bulk_action", args=["pid_provider", "pidproviderxml", "delete"]
        )
        return f"{url}?{urlencode({'id': ids}, doseq=True)}"

    def test_listing_offers_only_the_full_elimination(self):
        response = self.client.get(reverse(LIST_URL))
        self.assertContains(
            response, "Eliminate selected PID records and unpublish their articles"
        )
        self.assertNotContains(response, "Delete selected snippets")

    def test_confirmation_page_shows_the_selected_records(self):
        response = self.client.get(self.get_url(self.pusp.id))
        self.assertContains(response, "0103-6564-pusp-20-03-481")
        self.assertNotContains(response, "0034-8910-rsp-38-02-24")

    def test_confirmed_request_schedules_the_task(self):
        # do mesmo periódico: um lote não aceita mais de um
        PidProviderXML.objects.update(issn_print="0103-6564")
        with patch(DELAY) as mock_delay:
            response = self.client.post(
                self.get_url(self.pusp.id, self.rsp.id), {"confirmed": "on"}
            )
        self.assertEqual(response.status_code, 302)
        kwargs = mock_delay.call_args.kwargs
        self.assertCountEqual(
            kwargs["pid_provider_xml_ids"], [self.pusp.id, self.rsp.id]
        )
        self.assertEqual(kwargs["user_id"], self.user.id)
        # quem elimina é a tarefa
        self.assertEqual(PidProviderXML.objects.count(), 2)

    def test_request_without_confirmation_is_refused(self):
        with patch(DELAY) as mock_delay:
            response = self.client.post(self.get_url(self.pusp.id))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        mock_delay.assert_not_called()

    def test_select_all_is_refused(self):
        with patch(DELAY) as mock_delay:
            response = self.client.get(self.get_url("all"))
            self.assertEqual(response.context["items"], [])
            self.assertTrue(response.context["selected_all"])
            self.client.post(self.get_url("all"), {"confirmed": "on"})
        mock_delay.assert_not_called()

    def test_batch_over_the_limits_is_refused(self):
        url = self.get_url(self.pusp.id, self.rsp.id)
        with patch(DELAY) as mock_delay:
            response = self.client.get(url)
            self.assertContains(response, "only one journal, from up to 10 issues")
            self.assertNotContains(response, "Yes, eliminate")
            self.client.post(url, {"confirmed": "on"})
        mock_delay.assert_not_called()

    def test_record_already_eliminated(self):
        response = self.client.get(self.get_url(0))
        self.assertContains(response, "There is nothing to eliminate")

    def test_only_superuser_is_allowed(self):
        user = User.objects.create_user(username="staff", password="x")
        user.user_permissions.add(
            Permission.objects.get(codename="access_admin"),
            Permission.objects.get(codename="delete_pidproviderxml"),
        )
        self.client.force_login(user)
        with patch(DELAY) as mock_delay:
            self.client.post(self.get_url(self.pusp.id), {"confirmed": "on"})
        mock_delay.assert_not_called()

    def test_delete_of_a_single_record_leads_to_the_same_confirmation(self):
        url = reverse(
            "wagtailsnippets_pid_provider_pidproviderxml:delete", args=[self.pusp.id]
        )
        for method in (self.client.get, self.client.post):
            response = method(url)
            self.assertEqual(response.status_code, 302)
            self.assertIn(f"id={self.pusp.id}", response.url)
            self.assertIn("pidproviderxml/delete", response.url)
        self.assertTrue(PidProviderXML.objects.filter(pk=self.pusp.pk).exists())
