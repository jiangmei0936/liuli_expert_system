import json

from app import db
from app.training import feedback_store, migration, monitor
from tests.unit.training.test_feedback_governance import TrainingCase


class FeedbackMigrationTests(TrainingCase):
    def legacy(self, review_time="2001-01-02T00:00:00"):
        item, _, _ = self.image_item()
        card = {"metadata": {"scoring_backend_id": "qa-clip", "scoring_backend_version": "qa-v1"}}
        with db.db_session() as connection:
            connection.execute(
                "UPDATE score_items SET status='ready',ai_card_json=?,ai_score_total=82.5,"
                "ai_score_label='80-84',art_type_cn='素描头像',scored_at='2001-01-01T00:00:00' WHERE id=?",
                (json.dumps(card), item["id"]),
            )
            connection.execute(
                "INSERT INTO score_reviews "
                "(id,item_id,user_id,score_verdict,comment_verdict,ai_score_total,ai_score_label,created_at,updated_at) "
                "VALUES (?,?,?,'agree','agree',82.5,'80-84',?,?)",
                ("legacy-review", item["id"], self.teacher["id"], review_time, review_time),
            )
        return item

    def test_matching_weight_and_time_do_not_invent_a_deployment_batch(self):
        self.legacy()
        imported = migration.migrate_current(self.deployment)
        self.assertEqual((imported["predictions_imported"], imported["feedback_imported"]), (1, 1))
        feedback = feedback_store.list_feedback()["items"][0]
        self.assertEqual(feedback["model_id"], "qa-clip")
        self.assertIsNone(feedback["deployment_id"])
        self.assertIsNotNone(feedback["prediction_id"])
        self.assertEqual(feedback["review_category_origin"], "legacy_current_item")
        result = monitor.snapshot()
        self.assertEqual(result["statistics"]["review_count"], 0)
        self.assertEqual(result["unknown_source_reviews"], 1)
        repeated = migration.migrate_current(self.deployment)
        self.assertEqual((repeated["predictions_imported"], repeated["feedback_imported"]), (0, 0))

    def test_bad_legacy_timestamp_retains_the_review_without_source_claim(self):
        self.legacy(review_time="unknown old date")
        migration.migrate_current(self.deployment)
        feedback = feedback_store.list_feedback()["items"][0]
        self.assertIsNone(feedback["prediction_id"])
        self.assertEqual(feedback["snapshot"]["created_at"], "unknown old date")
        self.assertEqual(feedback["snapshot"]["legacy_time_status"], "unknown_captured_at")
        self.assertEqual(feedback["proposal"]["label"], "80-84")

    def test_timezone_offset_is_explicit_and_invalid_configuration_fails(self):
        self.assertEqual(
            migration.legacy_time("2001-01-02T00:00:00", "+08:00"),
            "2001-01-01T16:00:00.000000+00:00",
        )
        with self.assertRaises(ValueError):
            migration.migrate_current(self.deployment, legacy_offset="not-a-timezone")
