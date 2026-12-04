import unittest
from datetime import datetime
from unittest.mock import MagicMock

from publication.api.issue import IssuePayload
from publication.utils.issue import build_issue


class TestBuildIssuePublicationMonths(unittest.TestCase):
    def _issue(self, initial, final):
        issue = MagicMock()
        issue.publication_year = "2023"
        issue.volume = "53"
        issue.number = "1"
        issue.supplement = None
        issue.order = 1
        issue.created = datetime(2023, 1, 1)
        issue.updated = None
        issue.publication_initial_month_number = initial
        issue.publication_final_month_number = final
        return issue

    def test_sends_publication_months(self):
        data = build_issue(
            IssuePayload({}), "0044-5967-2023-v53-n1", self._issue(1, 3), "0044-596720230001"
        )
        self.assertEqual(data["publication_months"], {"range": [1, 3]})
        self.assertEqual(data["publication_year"], "2023")

    def test_omits_publication_months_when_unknown(self):
        data = build_issue(
            IssuePayload({}), "0044-5967-2023-v53-n1", self._issue(None, None), "0044-596720230001"
        )
        self.assertNotIn("publication_months", data)
