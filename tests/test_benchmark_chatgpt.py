"""Offline checks for the live benchmark's synthetic output evaluator."""
import unittest

from scripts.benchmark_chatgpt import CASES, checks_passed


def fixture_check(name, output):
    keep = next(keep for case_name, _, keep in CASES if case_name == name)
    return checks_passed(name, output, keep)


class BenchmarkFactChecks(unittest.TestCase):
    def test_time_accepts_faithful_phrasings(self):
        for text in (
            "הפגישה ביום שלישי בשעה 10:30, לא ב-11:00.",
            "הפגישה ביום שלישי לא ב־11:00 אלא ב־10:30.",
            "הפגישה ביום שלישי ב־10:30, ולא בשעה 11:00.",
        ):
            with self.subTest(text=text):
                self.assertTrue(fixture_check("time", text))

    def test_time_rejects_reversal_and_ambiguous_times(self):
        for text in (
            "הפגישה ביום שלישי בשעה 11:00, לא ב-10:30.",
            "הפגישה ביום שלישי לא ב־10:30 ולא ב־11:00.",
            "הפגישה ביום שלישי ב־10:30, לא ב־11:00:45.",
        ):
            with self.subTest(text=text):
                self.assertFalse(fixture_check("time", text))

    def test_numbers_accepts_faithful_phrasings(self):
        for text in (
            "המחיר 298 שקלים עבור 3 סרטונים, כולל 2 תיקונים.",
            "עבור 3 סרטונים עם 2 תיקונים המחיר ₪298.",
        ):
            with self.subTest(text=text):
                self.assertTrue(fixture_check("numbers", text))

    def test_numbers_rejects_wrong_amount_and_reversed_quantities_independently(self):
        for text in (
            "המחיר 2980 שקלים עבור 2 סרטונים, כולל 3 תיקונים.",
            "המחיר 2980 שקלים עבור 3 סרטונים, כולל 2 תיקונים.",
            "המחיר 298 שקלים עבור 2 סרטונים, כולל 3 תיקונים.",
            "המחיר 2,980 שקלים עבור 3 סרטונים, כולל 2 תיקונים.",
            "המחיר 298.5 שקלים עבור 3 סרטונים, כולל 2 תיקונים.",
        ):
            with self.subTest(text=text):
                self.assertFalse(fixture_check("numbers", text))
