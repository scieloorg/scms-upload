from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from collection.models import Language
from journal.models import Journal, JournalSection

User = get_user_model()


class JournalSectionCreateOrUpdateTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="section")
        self.language = Language.objects.create(code2="pt", creator=self.user)
        self.journal = Journal.objects.create(title="Journal", creator=self.user)

    def test_existing_section_is_returned_without_saving(self):
        section = self.journal.add_section(self.user, self.language, "A", "Artigos")

        with patch.object(JournalSection, "save") as mock_save:
            found = self.journal.add_section(self.user, self.language, "A", "Artigos")

        self.assertEqual(found, section)
        mock_save.assert_not_called()
