from django.contrib.auth import get_user_model
from django.test import TestCase

from pid_provider.elimination_limits import MAX_ISSUES, MAX_RECORDS, exceeds_limits
from pid_provider.models import PidProviderXML

User = get_user_model()


class EliminationLimitsTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="admin", password="x")

    def create_records(self, total=1, **kwargs):
        data = {"issn_print": "0103-6564", "pub_year": "2009", "volume": "1", **kwargs}
        for _ in range(total):
            PidProviderXML.objects.create(creator=self.user, **data)

    def assert_exceeds(self, expected):
        self.assertEqual(exceeds_limits(PidProviderXML.objects.all()), expected)

    def test_issues(self):
        for number in range(1, MAX_ISSUES + 1):
            self.create_records(number=str(number))
        self.assert_exceeds(False)
        self.create_records(number="11")
        self.assert_exceeds(True)

    def test_records(self):
        self.create_records(MAX_RECORDS)
        self.assert_exceeds(False)
        self.create_records()
        self.assert_exceeds(True)

    def test_journals(self):
        # o mesmo periódico, com ISSNs diferentes
        self.create_records(issn_electronic="1678-5177")
        self.create_records(issn_print=None, issn_electronic="1678-5177")
        self.assert_exceeds(False)
        self.create_records(issn_print="0034-8910")
        self.assert_exceeds(True)

    def test_record_without_issn_is_accepted_only_alone(self):
        self.create_records(issn_print=None)
        self.assert_exceeds(False)
        self.create_records(issn_print=None)
        self.assert_exceeds(True)
