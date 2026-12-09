"""app.scoring.queue.score_one 队列语义：faked score_image + stubbed DB，无真实写库。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.scoring import queue
from app.scoring.models import ArtEvalError, ScoreResult

_ITEM = {
    "id": "item-1",
    "relpath": "scores/2025-01-01/x.png",
    "original_name": "x.png",
    # 上传时人工选定的画种（建库事务写入 art_type_cn）
    "art_type_cn": "素描头像",
}


class ScoreOneTests(unittest.TestCase):
    def setUp(self):
        self.updates = []
        patcher = mock.patch.object(
            queue, "update_score_item",
            lambda item_id, **fields: self.updates.append((item_id, fields)),
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image = Path(self.tmp.name) / "x.png"
        self.image.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 8)

    def _data_file(self, exists=True):
        return mock.patch.object(
            queue, "data_file",
            lambda relpath: (
                self.image if exists else Path(self.tmp.name) / "missing.png"
            ),
        )

    def test_ready_stored_shape(self):
        result = ScoreResult(
            status="ready",
            image_url="https://oss/x.png",
            comment="test",
            score_total=87.0,
            score_label="85-89",
            grade="良好",
            art_type="sketch",
            art_type_cn="素描",
            detail_type="真人头像",
            card={"score": {"total": 87}},
        )
        with self._data_file(), mock.patch.object(
            queue, "score_image", lambda p, *, user_id: result
        ):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "ready")
        self.assertEqual(len(self.updates), 1)
        _, fields = self.updates[0]
        self.assertEqual(fields["status"], "ready")
        self.assertEqual(fields["ai_score_total"], 87.0)
        self.assertEqual(fields["ai_score_label"], "85-89")
        self.assertEqual(fields["ai_grade"], "良好")
        self.assertEqual(fields["art_type_cn"], "素描")
        self.assertEqual(fields["detail_type"], "真人头像")
        # card 即 data 层：worker 把人工画种写进 metadata
        self.assertEqual(
            json.loads(fields["ai_card_json"]),
            {
                "score": {"total": 87},
                "metadata": {"review_category": "素描头像"},
            },
        )
        self.assertIsNone(fields["error"])

    def test_gated_stored(self):
        result = ScoreResult(status="gated", image_url="u", comment="非手绘")
        with self._data_file(), mock.patch.object(
            queue, "score_image", lambda p, *, user_id: result
        ):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "gated")
        _, fields = self.updates[0]
        self.assertEqual(fields["status"], "gated")

    def test_retriable_error_goes_back_to_pending(self):
        def boom(path, *, user_id):
            raise ArtEvalError("评分服务超时 timeout（>900s）")

        with self._data_file(), mock.patch.object(queue, "score_image", boom):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "retry")
        _, fields = self.updates[0]
        self.assertEqual(fields["status"], "pending")
        self.assertIn("重试", fields["error"])

    def test_retriable_429(self):
        def boom(path, *, user_id):
            raise ArtEvalError("HTTP 429 rate limited")

        with self._data_file(), mock.patch.object(queue, "score_image", boom):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "retry")
        self.assertEqual(self.updates[0][1]["status"], "pending")

    def test_permanent_error_fails(self):
        def boom(path, *, user_id):
            raise ArtEvalError("评分任务失败 (status_code=500)")

        with self._data_file(), mock.patch.object(queue, "score_image", boom):
            status = queue.score_one(dict(_ITEM))
        # "500" 不在可重试片段里（502/503/504 才是），按永久失败落库
        self.assertEqual(status, "failed")
        self.assertEqual(self.updates[0][1]["status"], "failed")

    def test_unexpected_exception_fails(self):
        def boom(path, *, user_id):
            raise ValueError("unexpected")

        with self._data_file(), mock.patch.object(queue, "score_image", boom):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "failed")

    def test_uncategorized_fails_without_scoring(self):
        item = dict(_ITEM)
        item["art_type_cn"] = "未分类"
        item["art_type"] = ""
        item["detail_type"] = ""
        with self._data_file(), mock.patch.object(
            queue, "score_image", side_effect=AssertionError("不应被调用")
        ):
            status = queue.score_one(item)
        self.assertEqual(status, "failed")
        self.assertEqual(
            self.updates[0][1]["error"], "请选择画种后重新评分"
        )

    def test_empty_model_category_preserves_stored(self):
        card = {
            "score": {"total": 90.0},
            "prediction": {"pred_fine_score_band": "90-94"},
            "metadata": {
                "scoring_backend_id": "art-score-clip",
                "scoring_backend_version": "sha256:abc",
            },
        }
        result = ScoreResult(
            status="ready",
            image_url="",
            comment="",
            score_total=90.0,
            score_label="90-94",
            card=card,
        )
        with self._data_file(), mock.patch.object(
            queue, "score_image", lambda p, *, user_id: result
        ):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "ready")
        _, fields = self.updates[0]
        # 原生模型不产出画种：保留上传时人工写入的类别
        self.assertEqual(fields["art_type_cn"], "素描头像")
        self.assertEqual(fields["image_url"], "/media/score/item-1")
        stored = json.loads(fields["ai_card_json"])
        # 人工画种写进 card.metadata；分数/档位/溯源字段原样保留
        self.assertEqual(
            stored["metadata"]["review_category"], "素描头像"
        )
        self.assertEqual(stored["score"], {"total": 90.0})
        self.assertEqual(
            stored["prediction"], {"pred_fine_score_band": "90-94"}
        )
        self.assertEqual(
            stored["metadata"]["scoring_backend_id"], "art-score-clip"
        )
        self.assertEqual(
            stored["metadata"]["scoring_backend_version"], "sha256:abc"
        )

    def test_missing_image_fails_without_scoring(self):
        with self._data_file(exists=False), mock.patch.object(
            queue, "score_image", side_effect=AssertionError("不应被调用")
        ):
            status = queue.score_one(dict(_ITEM))
        self.assertEqual(status, "failed")
        self.assertEqual(self.updates[0][1]["error"], "图片文件缺失")


if __name__ == "__main__":
    unittest.main()
