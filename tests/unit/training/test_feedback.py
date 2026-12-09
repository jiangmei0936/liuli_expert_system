import unittest

from contracts.feedback import cumulative_feedback


class CumulativeFeedbackTests(unittest.TestCase):
    deployment = {
        "id": "deployment-1", "model_id": "model", "model_version": "v1",
        "activated_at": "2026-11-14T10:35:36+00:00",
    }

    def row(self, index, **updates):
        return {
            "seq": index + 1, "deployment_id": "deployment-1", "model_id": "model",
            "model_version": "v1", "user_id": "teacher", "item_id": f"item-{index}",
            "input_sha256": f"image-{index}", "score_verdict": "disagree" if index < 40 else "agree",
            "created_at": "2026-11-15T00:00:00+00:00",
            "predicted_at": "2026-11-14T12:00:00+00:00", **updates,
        }

    def test_exact_threshold_is_only_a_reminder(self):
        result = cumulative_feedback([self.row(i) for i in range(100)], self.deployment)
        self.assertEqual((result["image_count"], result["review_count"], result["disagree_count"]), (100, 100, 40))
        self.assertEqual(result["status"], "alert")
        self.assertEqual(result["rate"], 0.4)
        self.assertFalse(result["automatic_training"])

    def test_many_reviews_cannot_substitute_for_one_hundred_images(self):
        rows = [self.row(i, input_sha256="same-image", score_verdict="disagree") for i in range(120)]
        result = cumulative_feedback(rows, self.deployment)
        self.assertEqual((result["review_count"], result["image_count"]), (120, 1))
        self.assertEqual(result["status"], "insufficient_samples")

    def test_edits_replace_current_count_without_losing_historical_input(self):
        rows = [self.row(i) for i in range(100)]
        rows.append(self.row(0, seq=101, score_verdict="agree"))
        result = cumulative_feedback(rows, self.deployment)
        self.assertEqual((result["review_count"], result["disagree_count"]), (100, 39))
        self.assertEqual(result["status"], "normal")
        self.assertEqual(len(rows), 101)

    def test_no_rolling_expiry_but_other_deployments_and_unknown_sources_are_excluded(self):
        rows = [self.row(i, created_at="2028-01-01T00:00:00+00:00") for i in range(100)]
        rows.extend([
            self.row(200, deployment_id="deployment-2"),
            self.row(201, model_version="v2"),
            self.row(202, input_sha256=""),
            self.row(203, predicted_at="2026-11-13T00:00:00+00:00"),
            self.row(204, created_at="2026-11-15T00:00:00"),
        ])
        self.assertEqual(cumulative_feedback(rows, self.deployment)["review_count"], 100)

    def test_admin_exclusion_does_not_rewrite_raw_teacher_rejection(self):
        rows = [self.row(i, adjudication_state="excluded" if i < 40 else "accepted") for i in range(100)]
        result = cumulative_feedback(rows, self.deployment)
        self.assertEqual((result["disagree_count"], result["status"]), (40, "alert"))
        self.assertEqual((result["verified_review_count"], result["verified_disagree_count"]), (60, 0))
        self.assertEqual(result["excluded_count"], 40)
