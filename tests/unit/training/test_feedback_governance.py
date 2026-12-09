"""Domain state, frozen inputs and persisted reminder episodes, all synthetic."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from app import config, db
from app.training import adjudication, datasets, deployments, feedback_store, migration, monitor, predictions
from app.training.catalog import RevisionConflict, get_asset, get_dataset, get_sample
from app.training.storage import timestamp


class TrainingCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="liuli-feedback-state-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "scores").mkdir()
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(db, "DB_PATH", self.root / "app.db").start()
        for module in (config, adjudication, datasets, migration, monitor, predictions):
            mock.patch.object(module, "DATA_DIR", self.root).start()
        db.init_db()
        self.deployment = deployments.register_existing(
            model_id="qa-clip", model_version="qa-v1", service_url="http://qa-only:8011",
            activated_at="2000-01-01T00:00:00+00:00",
        )
        self.teacher = db.create_user("teacher_fixture", "unused-fixture-hash")
        self.sequence = 0

    def image_item(self):
        index = self.sequence
        self.sequence += 1
        path = self.root / "scores" / f"fixture-{index}.png"
        Image.new("RGB", (8, 8), (index % 256, index // 256, 37)).save(path)
        item = db.create_score_item(
            batch_date="2026-11-16", relpath=path.relative_to(self.root).as_posix(),
            original_name=path.name, uploader_user_id=None, status="pending",
        )
        return item, path, hashlib.sha256(path.read_bytes()).hexdigest()

    def ready(self):
        item, path, digest = self.image_item()
        card = {
            "score": {"total": 82.5},
            "metadata": {
                "input_sha256": digest, "scoring_backend_id": "qa-clip",
                "scoring_backend_version": "qa-v1", "scoring_deployment_id": self.deployment["id"],
            },
        }
        db.update_score_item(
            item["id"], status="ready", ai_card_json=json.dumps(card),
            ai_score_total=82.5, ai_score_label="80-84", art_type_cn="素描头像", scored_at=timestamp(),
        )
        return db.get_score_item(item["id"]), path

    def review(self, item, verdict="agree", teacher=None):
        row = db.upsert_score_review(
            item_id=item["id"], user_id=(teacher or self.teacher)["id"], prediction_id=item["prediction_id"],
            score_verdict=verdict, score_label_fixed="60-64" if verdict == "disagree" else "",
            score_value_fixed=62.0 if verdict == "disagree" else None, score_reason="",
            comment_verdict="disagree", comment_fixed="评论分歧不能计入评分偏差", comment_reason="fixture",
            ai_score_total=None, ai_score_label="",
        )
        with db.db_session() as connection:
            event = connection.execute(
                "SELECT id FROM training_feedback WHERE review_id=? ORDER BY seq DESC LIMIT 1", (row["id"],),
            ).fetchone()
        return feedback_store.get_feedback(event["id"])

    def decide(self, feedback, state="accepted", **changes):
        return adjudication.adjudicate(
            feedback["id"], expected_seq=feedback["seq"], state=state,
            reason="synthetic administrator verification", actor_id="fixture-admin", **changes,
        )


class FeedbackGovernanceTests(TrainingCase):
    def test_agreement_is_a_weak_band_not_a_fabricated_teacher_point(self):
        item, _ = self.ready()
        feedback = self.review(item)
        decision = self.decide(feedback)
        sample = get_sample(decision["sample_id"])
        self.assertIsNone(sample["point_score"])
        self.assertEqual((sample["label"], sample["label_type"], sample["weight"]), ("80-84", "AGREE_ONLY", 0.5))
        self.assertTrue(sample["eligible"])

    def test_unclassified_feedback_is_retained_but_not_publishable(self):
        item, _ = self.ready()
        decision = self.decide(self.review(item, "disagree"), category="未分类")
        sample = get_sample(decision["sample_id"])
        self.assertFalse(sample["eligible"])
        self.assertEqual(sample["point_score"], 62.0)
        with self.assertRaises(ValueError):
            datasets.publish("not eligible", [sample["id"]], actor_id="fixture-admin", parent_id=None)

    def test_teacher_revision_invalidates_only_current_source_and_not_frozen_version(self):
        item, _ = self.ready()
        first = self.review(item)
        decision = self.decide(first)
        old_annotation = decision["adopted_annotation_id"]
        version = datasets.publish("frozen", [decision["sample_id"]], actor_id="fixture-admin",
                                   parent_id=None, ratios=(1, 0, 0))
        manifest = self.root / version["manifest_relpath"]
        frozen_bytes = manifest.read_bytes()
        second = self.review(item, "disagree")
        self.assertNotEqual(first["id"], second["id"])
        pending = get_sample(decision["sample_id"])
        self.assertFalse(pending["eligible"])
        self.assertEqual(pending["approval_status"], "pending")
        with self.assertRaises(RevisionConflict):
            self.decide(first)
        accepted = self.decide(second)
        self.assertEqual(accepted["sample_id"], decision["sample_id"])
        self.assertEqual(get_sample(accepted["sample_id"])["point_score"], 62.0)
        self.assertEqual(get_dataset(version["id"])["members"][0]["annotation_id"], old_annotation)
        self.assertEqual(manifest.read_bytes(), frozen_bytes)

    def test_correction_requires_a_consistent_genuine_point_and_keeps_versions(self):
        item, _ = self.ready()
        feedback = self.review(item, "disagree")
        accepted = self.decide(feedback)
        with self.assertRaises(ValueError):
            self.decide(feedback, state="corrected", category="素描头像", label="70-74", point_score=90)
        corrected = self.decide(feedback, state="corrected", category="色彩静物", label="70-74", point_score=72)
        sample = get_sample(corrected["sample_id"])
        self.assertEqual((sample["category"], sample["label"], sample["point_score"]), ("色彩静物", "70-74", 72))
        self.assertEqual(len(sample["history"]), 2)
        self.assertNotEqual(corrected["adopted_annotation_id"], accepted["adopted_annotation_id"])
        excluded = self.decide(feedback, state="disputed")
        self.assertFalse(get_sample(excluded["sample_id"])["eligible"])

    def test_copied_feedback_asset_survives_removal_of_original_item(self):
        item, source = self.ready()
        feedback = self.review(item)
        decision = self.decide(feedback)
        copied = self.root / get_asset(decision["sample_id"])["relpath"]
        original_bytes = source.read_bytes()
        db.delete_score_item(item["id"])
        self.assertFalse(source.exists())
        retained = feedback_store.get_feedback(feedback["id"])
        self.assertEqual(adjudication.input_path(retained), copied)
        self.assertEqual(copied.read_bytes(), original_bytes)
        self.assertEqual(monitor.snapshot()["statistics"]["review_count"], 1)

    def test_category_at_review_time_is_not_rewritten_by_later_item_edits(self):
        item, _ = self.ready()
        feedback = self.review(item)
        db.set_score_item_category(item["id"], "色彩静物")
        retained = feedback_store.get_feedback(feedback["id"])
        self.assertEqual(retained["review_category"], "素描头像")
        self.assertEqual(retained["review_category_origin"], "review_time")

    def test_changes_compare_frozen_membership_not_last_experiment_time(self):
        item, _ = self.ready()
        first = self.review(item, "disagree")
        adopted = self.decide(first)
        reference = datasets.publish(
            "reference", [adopted["sample_id"]], actor_id="fixture-admin",
            parent_id=None, ratios=(1, 0, 0),
        )
        delta = datasets.changes(reference["id"])
        self.assertEqual(delta["counts"]["new_images"], 0)
        self.assertEqual(delta["counts"]["unseen_eligible_annotations"], 0)
        self.assertEqual(delta["counts"]["new_feedback_revisions"], 0)
        self.decide(first, state="corrected", category="素描头像", label="70-74", point_score=72)
        delta = datasets.changes(reference["id"])
        self.assertEqual(delta["counts"]["new_images"], 0)
        self.assertEqual(delta["counts"]["changed_existing_images"], 1)
        self.assertEqual(delta["new_eligible_sample_ids"], [adopted["sample_id"]])
        another, _ = self.ready()
        self.review(another)
        delta = datasets.changes(reference["id"])
        self.assertEqual(delta["counts"]["new_images"], 1)
        self.assertEqual(delta["counts"]["new_feedback_revisions"], 1)
        self.assertEqual(delta["counts"]["pending_feedback"], 1)

    def test_alert_episodes_are_saved_at_feedback_commit_and_do_not_launch_training(self):
        fixtures = [self.ready()[0] for _ in range(100)]
        feedbacks = [self.review(item, "disagree" if i < 40 else "agree") for i, item in enumerate(fixtures)]
        with db.db_session() as connection:
            records = connection.execute("SELECT * FROM training_reminders").fetchall()
        self.assertEqual(len(records), 1)  # No monitor GET was needed to retain the crossing.
        original_snapshot = records[0]["snapshot_json"]
        stats = json.loads(original_snapshot)
        self.assertEqual((stats["image_count"], stats["review_count"], stats["disagree_count"]), (100, 100, 40))
        self.assertFalse(stats["automatic_training"])
        monitor.acknowledge(records[0]["id"], "fixture-admin")
        self.review(fixtures[0], "agree")
        self.assertEqual(monitor.snapshot()["statistics"]["status"], "normal")
        self.review(fixtures[0], "disagree")
        result = monitor.snapshot()
        self.assertEqual(result["statistics"]["status"], "alert")
        self.assertEqual(len(result["reminders"]), 2)
        self.assertEqual(
            next(row for row in result["reminders"] if row["id"] == records[0]["id"])["snapshot_json"],
            original_snapshot,
        )
        self.decide(feedbacks[1], state="excluded")
        self.assertEqual(monitor.snapshot()["statistics"]["disagree_count"], 40)
