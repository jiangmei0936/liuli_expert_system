"""原始 bundle 档位表边界：逐例断言，不夹取不校准。"""

from __future__ import annotations

import unittest

from services.scorer.backends.bands import score_to_fine_band


class FineBandTests(unittest.TestCase):
    def test_boundaries_exact(self):
        for score, label in (
            (95.0, "95-98"),
            (94.999, "90-94"),
            (85.0, "85-89"),
            (50.0, "50-54"),
            (49.999, "30-50"),
            (29.99, "other"),
            (99.0, "other"),
        ):
            with self.subTest(score=score):
                self.assertEqual(score_to_fine_band(score), label)


if __name__ == "__main__":
    unittest.main()
