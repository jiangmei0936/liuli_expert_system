"""Independent boundary and counting fixtures for the training data contract."""

import unittest

from contracts.training import (
    band_for_score, evaluation_report, probability_vector, strict_five_point, summarize,
)


class TargetTests(unittest.TestCase):
    def test_real_valued_boundaries(self):
        for score, expected in [
            (0, "0-59"), (59.99, "0-59"), (60, "60-64"), (64.99, "60-64"),
            (65, "65-69"), (89.99, "85-89"), (90, "90-100"), (100, "90-100"),
        ]:
            self.assertEqual(band_for_score(score), expected)
        for invalid in (-1, 100.01, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                band_for_score(invalid)

    def test_soft_targets_require_a_distribution(self):
        self.assertEqual(probability_vector([0.5, 0.5, 0, 0, 0, 0, 0, 0])[:2], [0.5, 0.5])
        for invalid in ([0] * 8, [1] * 8, [1] * 7, [float("nan")] * 8, [True] + [0] * 7):
            with self.assertRaises(ValueError):
                probability_vector(invalid)

    def test_historical_subset_excludes_original_wide_labels(self):
        self.assertTrue(strict_five_point({"label": "70-74", "score_band_raw": "70-74"}))
        self.assertFalse(strict_five_point({"label": "70-74", "score_band_raw": "70-79"}))
        self.assertFalse(strict_five_point({"label": "0-59", "score_band_raw": "55-59"}))
        self.assertFalse(strict_five_point({"label": "90-100", "score_band_raw": "95-98"}))

    def test_report_pools_counts_not_source_percentages(self):
        rows = [
            {"sample_id": "a", "label": "60-64", "source_group": "yuanlun", "score_band_raw": "60-64"},
            {"sample_id": "b", "label": "70-74", "source_group": "expert", "score_band_raw": "70-74"},
            {"sample_id": "c", "label": "80-84", "source_group": "expert", "score_band_raw": "80-89"},
            {"sample_id": "d", "label": "90-100", "source_group": "dir_other", "score_band_raw": "90-100"},
        ]
        predictions = [
            {"sample_id": "a", "prediction": "60-64"},
            {"sample_id": "b", "prediction": "75-79"},
            {"sample_id": "c", "prediction": "60-64"},
            {"sample_id": "d", "prediction": "85-89"},
        ]
        result = evaluation_report(rows, predictions)
        all_rows = result["full_eight_band"]["mixed"]["total"]
        self.assertEqual(all_rows, {"n": 4, "correct": 1, "accuracy": 0.25, "pm1_correct": 3, "accuracy_pm1": 0.75})
        subset = result["strict_five_point"]["mixed"]["total"]
        self.assertEqual(subset, {"n": 2, "correct": 1, "accuracy": 0.5, "pm1_correct": 2, "accuracy_pm1": 1.0})
        self.assertIsNone(result["full_eight_band"]["mixed"]["by_band"]["0-59"]["accuracy"])
        self.assertEqual(result["full_eight_band"]["expert"]["by_band"]["70-74"]["pm1_correct"], 1)

    def test_incomplete_or_duplicate_predictions_are_not_silently_dropped(self):
        rows = [{"sample_id": "a", "label": "60-64", "source_group": "expert"}]
        for predictions in (
            [], [{"sample_id": "a", "prediction": "bogus"}],
            [{"sample_id": "a", "prediction": "60-64"}] * 2,
        ):
            with self.assertRaises(ValueError):
                evaluation_report(rows, predictions)

    def test_record_counts_and_distinct_files_are_separate(self):
        base = {
            "category": "素描头像", "label": "70-74", "source_group": "expert",
            "split": "train", "quality_status": "valid", "approval_status": "approved",
            "asset_sha256": "same-image",
        }
        result = summarize([base, {**base, "quality_status": "unclassified", "category": "未分类"}])
        self.assertEqual((result["total"], result["unique_images"], result["eligible"]), (2, 1, 1))
        self.assertEqual(result["category_bands"]["未分类"]["70-74"], 1)
