"""The eight-band and legacy eleven-band ordinal distances are not interchangeable."""

import unittest
from unittest.mock import patch

from app import eval_report, stats
from app.scoring.bands import LEGACY_SCHEMA, SIGLIP8_SCHEMA, point_in_band, review_bands
from contracts.training import BANDS


class ReviewBandSchemas(unittest.TestCase):
    def test_explicit_rubric_and_point_boundaries(self):
        self.assertEqual(review_bands(SIGLIP8_SCHEMA), list(BANDS))
        self.assertEqual(len(review_bands(LEGACY_SCHEMA)), 11)
        self.assertTrue(point_in_band(100, "90-100", SIGLIP8_SCHEMA))
        self.assertTrue(point_in_band(59.5, "0-59", SIGLIP8_SCHEMA))
        self.assertFalse(point_in_band(60, "0-59", SIGLIP8_SCHEMA))
        self.assertFalse(point_in_band(True, "0-59", SIGLIP8_SCHEMA))
        self.assertEqual(review_bands("unknown-v9"), [])

    def test_signed_offsets_preserve_both_rubrics(self):
        self.assertEqual(eval_report.band_delta("90-100", "85-89", schema=SIGLIP8_SCHEMA), 1)
        self.assertEqual(eval_report.band_delta("0-59", "65-69", schema=SIGLIP8_SCHEMA), -2)
        self.assertEqual(eval_report.band_delta("95-98", "85-89"), 2)
        self.assertIsNone(eval_report.band_delta("0-59", "65-69"))

    def test_band_only_scores_never_turn_into_midpoint_point_metrics(self):
        row = {"ai_score_band_schema": SIGLIP8_SCHEMA, "ai_score_label": "80-84",
               "score_label_fixed": "75-79", "score_verdict": "disagree"}
        self.assertIsNone(stats._ai_score(row))
        self.assertIsNone(stats._fixed_score(row))
        row["score_value_fixed"] = 77.5
        self.assertEqual(stats._fixed_score(row), 77.5)
        self.assertIsNone(stats._ai_score(row))
        self.assertEqual(stats._ai_score({"ai_score_label": "80-84"}), 82)

    def test_mixed_snapshot_counts_do_not_mix_indices(self):
        rows = [
            {"ai_score_band_schema": SIGLIP8_SCHEMA, "ai_score_label": "90-100",
             "score_label_fixed": "85-89", "score_verdict": "disagree"},
            {"ai_score_band_schema": SIGLIP8_SCHEMA, "ai_score_label": "0-59",
             "score_label_fixed": "65-69", "score_verdict": "disagree"},
            {"ai_score_label": "95-98", "score_label_fixed": "85-89", "score_verdict": "disagree"},
            {"ai_score_band_schema": SIGLIP8_SCHEMA, "ai_score_label": "80-84", "score_verdict": "agree"},
        ]
        self.assertEqual(stats.band_diff_distribution(rows), {
            "same": 1, "diff1": 1, "diff2": 2, "diff3plus": 0, "unknown": 0, "total": 4,
        })

    def test_report_uses_review_snapshot_not_rescored_item_rubric(self):
        item = {"id": "item", "status": "ready", "batch_date": "2026-01-01",
                "ai_score_label": "95-98", "ai_score_band_schema": LEGACY_SCHEMA}
        review = {"ai_score_label": "90-100", "score_label_fixed": "85-89",
                  "score_verdict": "disagree", "ai_score_band_schema": SIGLIP8_SCHEMA}
        with patch.object(eval_report, "list_score_items", return_value=[item]), \
             patch.object(eval_report, "_latest_review_by_item", return_value={"item": review}):
            grouped = eval_report._collect_rows()
        self.assertEqual([row["key"] for row in grouped["2026-01-01"]], ["high1"])
