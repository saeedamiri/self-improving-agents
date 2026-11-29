"""Protected test suite for stats.py - DO NOT MODIFY."""

import unittest

from stats import mean, maximum


class StatsTests(unittest.TestCase):
    def test_mean_basic(self):
        self.assertEqual(mean([1, 2, 3, 4]), 2.5)

    def test_mean_returns_float(self):
        result = mean([1, 2])
        self.assertIsInstance(result, float, f"mean must return float, got {type(result)}")

    def test_maximum(self):
        self.assertEqual(maximum([3, 9, 2]), 9)


if __name__ == "__main__":
    unittest.main()
