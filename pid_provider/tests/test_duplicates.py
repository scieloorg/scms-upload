from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from collection.models import Collection
from journal.models import OfficialJournal
from pid_provider.duplicates import (
    SAME_DATA,
    TO_CHECK,
    TooManyRecordsError,
    find_duplicates,
)
from pid_provider.models import CollectionPidV2, PidProviderXML

User = get_user_model()
ISSN_PRINT = "0103-6564"
ISSN_ELECTRONIC = "1678-5177"
TITLE = "Psicologia e cultura no Brasil"


class DuplicatesTestBase(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser(username="admin", password="x")
        OfficialJournal.objects.create(
            title="Psicologia USP",
            issn_print=ISSN_PRINT,
            issn_electronic=ISSN_ELECTRONIC,
            creator=self.user,
        )
        self.national = self.create_record(
            "A", titles=[TITLE], v2="S0103-65642009000300003", z_surnames="silva"
        )

    def create_record(self, v3, titles=None, **kwargs):
        data = {
            "issn_print": ISSN_PRINT,
            "pub_year": "2009",
            "volume": "20",
            "number": "3",
            "fpage": "481",
            "pkg_name": f"pkg-{v3}",
            **kwargs,
        }
        return PidProviderXML.objects.create(
            v3=v3,
            readable_data={"article_titles": titles or [], "surnames": []},
            creator=self.user,
            **data,
        )

    def find(self, **kwargs):
        records = PidProviderXML.objects.all()
        return [
            (group.ids, group.status)
            for group in find_duplicates(records.filter(**kwargs), records)
        ]


class FindDuplicatesTest(DuplicatesTestBase):
    def assert_result(self, other, status):
        expected = [({self.national.id, other.id}, status)] if status else []
        self.assertEqual(self.find(), expected)

    def test_same_page_and_same_title(self):
        self.assert_result(self.create_record("B", titles=[TITLE.upper()]), SAME_DATA)

    def test_same_page_and_same_authors_without_title(self):
        self.assert_result(self.create_record("B", z_surnames="silva"), SAME_DATA)

    def test_same_page_without_data_must_be_checked(self):
        # caso típico do registro excedente: sem título, sem autores e com o
        # corpo diferente
        PidProviderXML.objects.filter(pk=self.national.pk).update(z_partial_body="x")
        self.assert_result(self.create_record("B", z_partial_body="y"), TO_CHECK)

    def test_same_page_and_different_data_are_different_articles(self):
        self.assert_result(
            self.create_record("B", titles=["Errata"], z_surnames="souza"), None
        )

    def test_same_page_and_authors_with_different_title_must_be_checked(self):
        self.assert_result(
            self.create_record("B", titles=["Errata"], z_surnames="silva"), TO_CHECK
        )

    def test_same_page_and_different_authors_without_title(self):
        self.assert_result(self.create_record("B", z_surnames="souza"), None)

    def test_same_title_in_another_page_is_not_a_duplicate(self):
        self.assert_result(self.create_record("B", titles=[TITLE], fpage="1"), None)

    def test_same_doi_with_wrong_page(self):
        PidProviderXML.objects.filter(pk=self.national.pk).update(main_doi="10.1/ABC")
        other = self.create_record(
            "B", titles=[TITLE], fpage="1", main_doi="10.1/abc"
        )
        self.assert_result(other, SAME_DATA)

    def test_same_elocation_id(self):
        PidProviderXML.objects.filter(pk=self.national.pk).update(
            fpage=None, elocation_id="e10"
        )
        other = self.create_record(
            "B", titles=[TITLE], fpage=None, elocation_id="e10"
        )
        self.assert_result(other, SAME_DATA)

    def test_another_issue_is_not_compared(self):
        self.assert_result(self.create_record("B", titles=[TITLE], number="2"), None)

    def test_year_comes_from_the_pid_v2_and_number_ignores_zeros(self):
        other = self.create_record(
            "B",
            titles=[TITLE],
            v2="S1678-51772009000300003",
            pub_year="2026",
            number="03",
            issn_print=None,
            issn_electronic=ISSN_ELECTRONIC,
        )
        self.assert_result(other, SAME_DATA)

    def test_three_records_are_a_single_group(self):
        ids = {self.national.id}
        ids.add(self.create_record("B", titles=[TITLE]).id)
        ids.add(self.create_record("C").id)
        self.assertEqual(self.find(), [(ids, TO_CHECK)])

    def test_only_groups_with_a_selected_record(self):
        ids = {self.national.id, self.create_record("B", titles=[TITLE]).id}
        self.create_record("C", titles=[TITLE], number="2")
        self.create_record("D", titles=[TITLE], number="2")
        self.assertEqual(len(self.find()), 2)
        # o outro registro do grupo vem junto, mesmo sem ter sido selecionado
        self.assertEqual(self.find(v3="B"), [(ids, SAME_DATA)])
        self.assertEqual(self.find(v3="other"), [])

    def test_another_journal_is_not_compared(self):
        self.assert_result(
            self.create_record("B", titles=[TITLE], issn_print="0034-8910"), None
        )

    def test_number_of_queries_does_not_depend_on_the_number_of_records(self):
        for index in range(10):
            self.create_record(f"B{index}", titles=[TITLE])
        with self.assertNumQueries(4):
            self.find()

    def test_too_many_records(self):
        self.create_record("B")
        with patch("pid_provider.duplicates.MAX_RECORDS", 1):
            with self.assertRaises(TooManyRecordsError):
                self.find()


class DuplicatesListingTest(DuplicatesTestBase):
    def setUp(self):
        super().setUp()
        self.other = self.create_record(
            "B",
            titles=[TITLE],
            issn_print=None,
            issn_electronic=ISSN_ELECTRONIC,
            pkg_name="psi",
        )
        CollectionPidV2.objects.create(
            pid_provider_xml=self.other,
            collection=Collection.objects.create(acron="psi", creator=self.user),
            journal_acron="psicousp",
            pid_v2="S1678-51772009000300003",
            creator=self.user,
        )
        self.single = self.create_record("C", titles=["Errata"], fpage="1")
        self.client.force_login(self.user)
        self.url = reverse("wagtailsnippets_pid_provider_pidproviderxml:list")

    def get_response(self, **params):
        response = self.client.get(self.url, params)
        self.assertEqual(response.status_code, 200)
        return response

    def get_listed(self, **params):
        response = self.get_response(**params)
        return [record.v3 for record in response.context["object_list"]]

    def test_listing_without_the_filter_is_the_same(self):
        self.assertCountEqual(self.get_listed(), ["A", "B", "C"])
        self.assertNotContains(self.get_response(), "What matches:")

    def test_only_duplicates_are_listed(self):
        self.assertEqual(self.get_listed(duplicates="yes"), ["A", "B"])

    def test_duplicates_with_the_other_filters_and_the_search(self):
        for params, expected in (
            ({"journal_acron": "psicousp"}, ["A", "B"]),
            ({"pkg_name": "psi"}, ["A", "B"]),
            ({"q": "psi"}, ["A", "B"]),
            ({"volume": "20", "number": "3"}, ["A", "B"]),
            ({"volume": "21"}, []),
            ({"pkg_name": "pkg-C"}, []),
        ):
            with self.subTest(params=params):
                self.assertEqual(
                    self.get_listed(duplicates="yes", **params), expected
                )

    def test_groups_show_what_matches_and_can_be_selected(self):
        response = self.get_response(duplicates="yes")
        self.assertContains(response, "What matches:", count=1)
        group = response.context["object_list"][0].duplicated_group
        self.assertEqual(group.matched, {"fpage", "titles"})
        self.assertEqual(len(group.matched_labels), 2)
        self.assertContains(response, TITLE)
        self.assertContains(response, "data-bulk-action-checkbox", count=2)
        self.assertContains(response, "Eliminate selected PID records")

    def test_records_of_a_group_are_in_the_same_page(self):
        self.create_record("D", titles=["Errata"], fpage="1")
        with patch("pid_provider.views.PidProviderXMLIndexView.groups_per_page", 1):
            self.assertEqual(self.get_listed(duplicates="yes"), ["A", "B"])
            self.assertEqual(self.get_listed(duplicates="yes", p=2), ["C", "D"])

    def test_too_many_records(self):
        with patch("pid_provider.duplicates.MAX_RECORDS", 1):
            response = self.get_response(duplicates="yes")
        self.assertContains(response, "Please add a filter")

    def test_no_duplicates(self):
        response = self.get_response(duplicates="yes", volume="21")
        self.assertContains(response, "No duplicated records were found")

    def test_export(self):
        response = self.client.get(self.url, {"duplicates": "yes", "export": "csv"})
        content = b"".join(response.streaming_content).decode()
        self.assertIn("pkg-A", content)
        self.assertNotIn("pkg-C", content)
