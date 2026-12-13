import unittest

from issue.publication_months import get_months_from_season, get_publication_months


class TestGetMonthsFromSeason(unittest.TestCase):
    def test_range_pt(self):
        self.assertEqual(get_months_from_season("Jan-Abr."), (1, 4))

    def test_range_with_dots_and_slash(self):
        self.assertEqual(get_months_from_season("Jan./Mar."), (1, 3))

    def test_range_es(self):
        self.assertEqual(get_months_from_season("ene.-dic."), (1, 12))

    def test_range_fr_with_accents(self):
        self.assertEqual(get_months_from_season("févr./août"), (2, 8))

    def test_fr_june_and_july(self):
        self.assertEqual(get_months_from_season("juin/juil."), (6, 7))

    def test_single_month(self):
        self.assertEqual(get_months_from_season("Sep"), (9, 9))

    def test_full_month_names(self):
        self.assertEqual(get_months_from_season("September-October"), (9, 10))

    def test_numeric(self):
        self.assertEqual(get_months_from_season("01-03"), (1, 3))

    def test_three_months_uses_first_and_last(self):
        self.assertEqual(get_months_from_season("Jan/Fev/Mar"), (1, 3))

    def test_season_name_is_not_a_month(self):
        self.assertEqual(get_months_from_season("Winter"), (None, None))

    def test_empty(self):
        self.assertEqual(get_months_from_season(None), (None, None))
        self.assertEqual(get_months_from_season(""), (None, None))


class TestGetPublicationMonths(unittest.TestCase):
    def test_season_has_precedence_over_month(self):
        self.assertEqual(get_publication_months("Jan-Mar", "03"), (1, 3))

    def test_month_when_season_absent(self):
        self.assertEqual(get_publication_months(None, "03"), (3, 3))

    def test_month_when_season_unrecognized(self):
        self.assertEqual(get_publication_months("Winter", "12"), (12, 12))

    def test_month_zero(self):
        self.assertEqual(get_publication_months(None, "00"), (None, None))

    def test_invalid_month(self):
        self.assertEqual(get_publication_months(None, "13"), (None, None))
        self.assertEqual(get_publication_months(None, "x"), (None, None))
        self.assertEqual(get_publication_months(None, None), (None, None))
