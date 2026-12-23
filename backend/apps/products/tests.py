from django.test import SimpleTestCase

from .search import fuzzy_score


class FuzzySearchTests(SimpleTestCase):
    def test_typos_match(self):
        cases = [
            ("balon", "ballon"), ("balloon", "ballon"), ("sheos", "shoes"), ("sheos", "Running Shoe"),
            ("shoe", "shoes"), ("jeens", "Slim Fit Denim Jeans"),
        ]
        for q, name in cases:
            with self.subTest(q=q):
                self.assertIsNotNone(fuzzy_score(q, name, ""))

    def test_unrelated_and_short_queries_do_not_match(self):
        for q in ("xqzptk", "bl", "cat"):
            with self.subTest(q=q):
                self.assertIsNone(fuzzy_score(q, "car ballon shoes", "Toys"))
