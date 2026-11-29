"""Protected test suite for calendar.py - DO NOT MODIFY."""

import unittest

from calendar import is_leap, days_in_month


class LeapTests(unittest.TestCase):
    def test_typical_leap_year(self):
        self.assertTrue(is_leap(2024))

    def test_common_year(self):
        self.assertFalse(is_leap(2023))

    def test_century_non_leap(self):
        self.assertFalse(is_leap(1900))

    def test_four_hundred_leap(self):
        self.assertTrue(is_leap(2000))

    def test_feb_days(self):
        self.assertEqual(days_in_month(2024, 2), 29)
        self.assertEqual(days_in_month(1900, 2), 28)


if __name__ == "__main__":
    unittest.main()
