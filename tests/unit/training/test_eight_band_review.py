"""八档审判路由普通回归：schema 按条目/绑定预测解析，legacy 口径不变。

全部为路由层 mock（不写库），验证 siglip2_8band_v1 档可选、agree/disagree、
点分边界（100 合法、越界拒绝、半分边界按 band_for_score 归属）、
绑定旧版本预测时校验随快照版本、legacy 11 档兼容。
"""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi.testclient import TestClient

import app.main as app_main

SIGLIP8 = "siglip2_8band_v1"
LEGACY = "legacy_review_bands_v1"


def _item(schema=None):
    item = {"id": "sc_1", "status": "ready", "ai_score_total": 92.0,
            "ai_score_label": "90-100", "art_type_cn": "素描头像"}
    if schema is not None:
        item["ai_score_band_schema"] = schema
    return item


def _post(schema, verdict="disagree", label="", value=None,
          prediction_id=None, prediction=None):
    captured = {}
    body = {"score_verdict": verdict, "comment_verdict": "agree",
            "score_label_fixed": label, "score_value_fixed": value}
    if prediction_id:
        body["prediction_id"] = prediction_id

    def fake_upsert(**kwargs):
        captured.update(kwargs)
        return {"id": "sr_1", "ai_score_band_schema": kwargs["score_band_schema"]}

    patches = [
        mock.patch.object(app_main, "require_user",
                          return_value={"id": "usr_x", "username": "expert1"}),
        mock.patch.object(app_main, "get_score_item",
                          return_value=_item(schema)),
        mock.patch.object(app_main, "score_reviews_by_user",
                          return_value={"sc_1": {"id": "sr_old"}}),
        mock.patch.object(app_main, "upsert_score_review", fake_upsert),
    ]
    for patch in patches:
        patch.start()
    try:
        with mock.patch(
                "app.training.predictions.for_review",
                return_value=prediction):
            client = TestClient(app_main.app, raise_server_exceptions=False)
            return client.post("/api/score/items/sc_1/review", json=body), captured
    finally:
        for patch in reversed(patches):
            patch.stop()


class EightBandReviewCase(unittest.TestCase):
    def test_highest_band_and_point_100_accepted(self):
        response, captured = _post(SIGLIP8, label="90-100", value=100)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["score_label_fixed"], "90-100")
        self.assertEqual(captured["score_value_fixed"], 100)
        self.assertEqual(captured["score_band_schema"], SIGLIP8)

    def test_lowest_band_boundary_scores(self):
        response, _ = _post(SIGLIP8, label="0-59", value=0)
        self.assertEqual(response.status_code, 200)
        response, _ = _post(SIGLIP8, label="0-59", value=59.5)
        self.assertEqual(response.status_code, 200)
        response, _ = _post(SIGLIP8, label="85-89", value=89.5)
        self.assertEqual(response.status_code, 200)

    def test_out_of_band_and_foreign_labels_rejected(self):
        response, _ = _post(SIGLIP8, label="90-100", value=89.5)
        self.assertEqual(response.status_code, 400)
        response, _ = _post(SIGLIP8, label="0-59", value=60)
        self.assertEqual(response.status_code, 400)
        response, _ = _post(SIGLIP8, label="90-94", value=92)  # 旧11档标签
        self.assertEqual(response.status_code, 400)
        response, _ = _post(SIGLIP8, label="50以下", value=45)
        self.assertEqual(response.status_code, 400)

    def test_agree_carries_schema_without_point(self):
        response, captured = _post(SIGLIP8, verdict="agree")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["score_label_fixed"], "")
        self.assertIsNone(captured["score_value_fixed"])
        self.assertEqual(captured["score_band_schema"], SIGLIP8)

    def test_bound_legacy_prediction_validates_against_snapshot_schema(self):
        """条目已是八档，但显式绑定的旧预测快照仍按 legacy 档校验。"""
        prediction = {"id": "prediction_old", "score_total": 82.0,
                      "score_label": "80-84", "label_schema": LEGACY}
        response, captured = _post(
            SIGLIP8, label="80-84", value=82,
            prediction_id="prediction_old", prediction=prediction)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["score_band_schema"], LEGACY)
        # 同一快照下八档专属标签仍被拒
        response, _ = _post(SIGLIP8, label="90-100", value=95,
                            prediction_id="prediction_old",
                            prediction=prediction)
        self.assertEqual(response.status_code, 400)


class LegacyReviewCase(unittest.TestCase):
    def test_legacy_item_keeps_eleven_bands(self):
        response, captured = _post(None, label="80-84", value=82)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["score_band_schema"], LEGACY)

    def test_legacy_fine_grained_label_still_folds(self):
        response, captured = _post(None, label="45-49", value=46)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(captured["score_label_fixed"], "50以下")

    def test_legacy_rejects_eight_band_label(self):
        response, _ = _post(None, label="90-100", value=95)
        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
