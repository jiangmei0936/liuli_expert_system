"""app.scoring.results.build_result：结果结构化的离线测试。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from app.scoring.models import ArtEvalError
from app.scoring.results import build_result

from tests.unit.support import READY_RESULT


class BuildResultTests(unittest.TestCase):
    def test_ready_card_fields(self):
        res = build_result("https://oss/x.png", dict(READY_RESULT))
        self.assertEqual(res.status, "ready")
        self.assertEqual(res.score_total, 87.0)
        self.assertEqual(res.grade, "良好")
        self.assertEqual(res.score_label, "85-89")
        self.assertEqual(res.art_type, "sketch")
        self.assertEqual(res.art_type_cn, "素描")
        self.assertEqual(res.detail_type, "真人头像")
        self.assertEqual(res.comment, "test")
        self.assertEqual(res.card, READY_RESULT["data"])

    def test_recognized_false_is_gated(self):
        result = {
            "status_code": 200,
            "success": True,
            "art_type_recognized": False,
            "message": "非手绘作品",
            "data": {"brief_description": "这是一张照片"},
        }
        res = build_result("u", result)
        self.assertEqual(res.status, "gated")
        self.assertEqual(res.comment, "这是一张照片")

    def test_empty_score_payload_is_gated(self):
        result = {
            "status_code": 200,
            "success": True,
            "art_type_recognized": True,
            "message": "无评分数据",
            "data": {},
        }
        self.assertEqual(build_result("u", result).status, "gated")

    def test_explicit_failure_raises_not_gated(self):
        for result in (
            {"status_code": 200, "success": False, "message": "backend boom"},
            {"status_code": 500, "success": True, "message": "HTTP 500"},
            {"status_code": 429, "message": "rate limited"},
        ):
            with self.assertRaises(ArtEvalError):
                build_result("u", result)

    @staticmethod
    def _native_result(total, band):
        return {
            "status_code": 200,
            "success": True,
            "art_type_recognized": True,
            "data": {
                "score": {"total": total},
                "total_score": {"label": band},
                "prediction": {"pred_fine_score_band": band},
                "metadata": {},
            },
        }

    def test_native_low_band_maps_to_platform_bucket(self):
        res = build_result("u", self._native_result(49.5, "30-50"))
        self.assertEqual(res.score_total, 49.5)
        self.assertEqual(res.score_label, "50以下")
        # 原始 prediction 档位不改动，只换展示标签
        self.assertEqual(
            res.card["prediction"]["pred_fine_score_band"], "30-50"
        )

    def test_native_other_below_50_maps_to_low_bucket(self):
        res = build_result("u", self._native_result(29.99, "other"))
        self.assertEqual(res.score_total, 29.99)
        self.assertEqual(res.score_label, "50以下")

    def test_native_other_above_range_keeps_score_no_label(self):
        res = build_result("u", self._native_result(99.0, "other"))
        self.assertEqual(res.status, "ready")
        self.assertEqual(res.score_total, 99.0)
        self.assertEqual(res.score_label, "")

    def test_failure_keeps_status_code_and_message(self):
        # 重试分类要靠数字码（429/502/503/504）与正文同时出现
        for code, message in ((429, "busy"), (503, "upstream busy")):
            with self.assertRaises(ArtEvalError) as ctx:
                build_result(
                    "u",
                    {"status_code": code, "success": False, "message": message},
                )
            self.assertIn(str(code), str(ctx.exception))
            self.assertIn(message, str(ctx.exception))

    def test_failure_scrubs_secret_before_truncation(self):
        # 密钥值出现在第 ~490 字符：先截断再脱敏会残留半截值，必须先脱敏
        sentinel = "SENTINEL-partial-1122334455"
        filler = "e" * 470
        message = filler + sentinel + "tail-tail-tail"
        with mock.patch.dict(
            os.environ, {"BR_PARTIAL_API_KEY": sentinel}, clear=False
        ):
            with self.assertRaises(ArtEvalError) as ctx:
                build_result(
                    "u",
                    {"status_code": 503, "success": False, "message": message},
                )
        msg = str(ctx.exception)
        self.assertNotIn(sentinel, msg)
        self.assertNotIn(sentinel[:10], msg)  # 半截密钥也不许漏
        self.assertIn("503", msg)


if __name__ == "__main__":
    unittest.main()
