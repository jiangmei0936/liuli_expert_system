"""评分→预测→审判溯源钩子：同一事务、旧快照绑定、版本冲突回滚（全部临时库）。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from unittest import mock

from PIL import Image

import app.main as app_main
from app import auth, db
from app.training import deployments, monitor, predictions
from app.training.storage import init_schema


def _card(pred_sha: str, deployment_id: str, **metadata) -> str:
    meta = {
        "scoring_backend_id": "art-score-clip",
        "scoring_backend_version": "v-test",
        "input_sha256": pred_sha,
        "scoring_deployment_id": deployment_id,
        "score_band_schema": "legacy_review_bands_v1",
    }
    meta.update(metadata)
    return json.dumps({"metadata": meta, "score": {"total": 0}})


class _Harness:
    """临时库 + 真实小图 + 已登记假部署 + 一名专家；绝不碰正式库。"""

    def __init__(self, test: unittest.TestCase):
        self.tmp = tempfile.TemporaryDirectory(prefix="liuli-prov-")
        test.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        (root / "scores").mkdir(parents=True)
        # predictions.record 按 relpath 读字节算输入哈希，文件必须真实存在
        for name in ("t-a.png", "t-b.png"):
            Image.new("RGB", (8, 8), (200, 100, 50)).save(root / "scores" / name)
        self._old = db.DB_PATH
        db.DB_PATH = root / "app.db"
        test.addCleanup(setattr, db, "DB_PATH", self._old)
        for module in (predictions, monitor):
            patcher = mock.patch.object(module, "DATA_DIR", root)
            patcher.start()
            test.addCleanup(patcher.stop)
        db.init_db()
        init_schema()
        # 假部署让卡片能带真实 deployment_id；register_existing 不会切换评分端点
        self.deployment = deployments.register_existing(
            model_id="art-score-clip", model_version="v-test",
            service_url="http://native-qa:8011",
            activated_at="2000-01-01T00:00:00+00:00",
        )
        self.user = auth.create_account("expert1", "password123")
        self.item = db.create_score_item(
            batch_date="2026-11-16", relpath="scores/t-a.png",
            original_name="a.png", uploader_user_id=None, status="pending",
        )
        self.item_b = db.create_score_item(
            batch_date="2026-11-16", relpath="scores/t-b.png",
            original_name="b.png", uploader_user_id=None, status="pending",
        )

    def ready(self, item_id: str, total: float, label: str, sha: str):
        db.update_score_item(
            item_id, status="ready",
            ai_card_json=_card(sha, self.deployment["id"]),
            ai_score_total=total, ai_score_label=label,
        )
        return db.get_score_item(item_id)["prediction_id"]

    def review(self, item_id: str, prediction_id=None, verdict: str = "agree"):
        return db.upsert_score_review(
            item_id=item_id, user_id=self.user["id"],
            score_verdict=verdict,
            score_label_fixed="60-64" if verdict == "disagree" else "",
            score_value_fixed=62.0 if verdict == "disagree" else None,
            score_reason="", comment_verdict="agree", comment_fixed="",
            comment_reason="", ai_score_total=None, ai_score_label="",
            prediction_id=prediction_id,
        )

    def feedback_rows(self):
        with db.db_session() as conn:
            return conn.execute(
                "SELECT * FROM training_feedback ORDER BY seq"
            ).fetchall()


class PredictionRecordTests(unittest.TestCase):
    def setUp(self):
        self.h = _Harness(self)

    def test_ready_result_creates_immutable_prediction(self):
        pred_id = self.h.ready(self.h.item["id"], 82.5, "80-84", "ab" * 32)
        item = db.get_score_item(self.h.item["id"])
        self.assertEqual(item["prediction_id"], pred_id)
        card = item["ai_card"]
        self.assertEqual(card["metadata"]["training_prediction_id"], pred_id)
        with db.db_session() as conn:
            row = conn.execute(
                "SELECT * FROM training_predictions WHERE id=?", (pred_id,)
            ).fetchone()
        self.assertEqual(row["item_id"], self.h.item["id"])
        self.assertEqual(row["deployment_id"], self.h.deployment["id"])
        self.assertEqual(row["model_id"], "art-score-clip")
        self.assertEqual(row["input_sha256"], "ab" * 32)
        self.assertEqual(row["score_total"], 82.5)
        self.assertEqual(row["score_label"], "80-84")

    def test_rescore_creates_second_prediction(self):
        first = self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        second = self.h.ready(self.h.item["id"], 71.0, "70-74", "bb" * 32)
        self.assertNotEqual(first, second)
        self.assertEqual(db.get_score_item(self.h.item["id"])["prediction_id"], second)

    def test_partial_ai_update_clears_provenance(self):
        self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        db.update_score_item(self.h.item["id"], ai_score_total=90.0)
        self.assertIsNone(db.get_score_item(self.h.item["id"])["prediction_id"])


class ReviewBindingTests(unittest.TestCase):
    def setUp(self):
        self.h = _Harness(self)

    def test_review_appends_feedback_snapshot(self):
        pred_id = self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        review = self.h.review(self.h.item["id"], prediction_id=pred_id)
        self.assertEqual(review["ai_score_total"], 82.5)
        self.assertEqual(review["ai_score_label"], "80-84")
        rows = self.h.feedback_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["prediction_id"], pred_id)
        self.assertEqual(rows[0]["item_id"], self.h.item["id"])
        snapshot = json.loads(rows[0]["snapshot_json"])
        self.assertEqual(snapshot["ai_score_total"], 82.5)

    def test_old_prediction_reviewed_after_rescore(self):
        pred1 = self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        self.h.ready(self.h.item["id"], 71.0, "70-74", "bb" * 32)
        # 重评之后教师仍可对旧快照合法留档：快照取自 pred1 而不是当前 pred2
        review = self.h.review(self.h.item["id"], prediction_id=pred1)
        self.assertEqual(review["ai_score_total"], 82.5)
        self.assertEqual(self.h.feedback_rows()[-1]["prediction_id"], pred1)

    def test_missing_or_foreign_prediction_rejected_atomically(self):
        pred_other = self.h.ready(self.h.item_b["id"], 60.0, "60-64", "cc" * 32)
        with self.assertRaises(predictions.StalePrediction):
            self.h.review(self.h.item["id"], prediction_id=pred_other)
        with self.assertRaises(predictions.StalePrediction):
            self.h.review(self.h.item["id"], prediction_id="prediction_missing")
        # 回滚完整：没有审判、没有反馈
        self.assertEqual(self.h.feedback_rows(), [])
        self.assertEqual(db.score_reviews_by_user(self.h.user["id"]), {})

    def test_versioned_prediction_requires_explicit_token(self):
        self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        # 有版本保护的当前预测：不带 token 提交一律要求刷新
        with self.assertRaises(predictions.StalePrediction):
            self.h.review(self.h.item["id"])

    def test_legacy_unversioned_prediction_allows_plain_review(self):
        # 旧数据：卡片没有模型身份 → 预测来源未知，但不拦教师审判
        db.update_score_item(
            self.h.item["id"], status="ready",
            ai_card_json=_card("dd" * 32, self.h.deployment["id"],
                               scoring_backend_id=None,
                               scoring_backend_version=None,
                               scoring_deployment_id=None),
            ai_score_total=77.0, ai_score_label="75-79",
        )
        review = self.h.review(self.h.item["id"])
        self.assertEqual(review["ai_score_total"], 77.0)
        rows = self.h.feedback_rows()
        self.assertEqual(len(rows), 1)

    def test_review_edit_appends_new_feedback_seq(self):
        pred_id = self.h.ready(self.h.item["id"], 82.5, "80-84", "aa" * 32)
        self.h.review(self.h.item["id"], prediction_id=pred_id)
        self.h.review(self.h.item["id"], prediction_id=pred_id, verdict="disagree")
        rows = self.h.feedback_rows()
        self.assertEqual(len(rows), 2)
        self.assertLess(rows[0]["seq"], rows[1]["seq"])
        self.assertEqual(json.loads(rows[0]["snapshot_json"])["score_verdict"], "agree")
        self.assertEqual(json.loads(rows[1]["snapshot_json"])["score_verdict"], "disagree")


class ReviewRouteConflictTests(unittest.TestCase):
    def test_stale_prediction_maps_to_409(self):
        from unittest import mock

        from fastapi.testclient import TestClient

        with mock.patch.object(
            app_main, "require_user",
            return_value={"id": "usr_x", "username": "expert1"},
        ), mock.patch.object(
            app_main, "get_score_item",
            return_value={"id": "sc_1", "status": "ready",
                          "ai_score_total": 80.0, "ai_score_label": "80-84",
                          "art_type_cn": "素描头像"},
        ), mock.patch.object(
            app_main, "score_reviews_by_user", return_value={"sc_1": {}},
        ), mock.patch.object(
            app_main, "upsert_score_review",
            side_effect=predictions.StalePrediction("AI 预测已更新，请刷新作品后再提交"),
        ):
            client = TestClient(app_main.app, raise_server_exceptions=False)
            response = client.post(
                "/api/score/items/sc_1/review",
                json={
                    "score_verdict": "agree", "comment_verdict": "agree",
                    "prediction_id": "prediction_old",
                },
            )
        self.assertEqual(response.status_code, 409)
        self.assertIn("刷新", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
