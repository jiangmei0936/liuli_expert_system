"""contracts/scoring.py 的 v1 协议校验。"""

from __future__ import annotations

import unittest

from pydantic import ValidationError

from contracts import scoring


class ContractTests(unittest.TestCase):
    def test_valid_envelope(self):
        env = scoring.ScoreEnvelope.model_validate(
            {
                "api_version": "1",
                "model": {"id": "m", "version": "v1"},
                "image_url": "https://oss/x.jpg",
                "result": {"success": True, "data": {}},
            }
        )
        self.assertEqual(env.api_version, "1")
        self.assertTrue(env.result["success"])

    def test_fixed_api_version(self):
        # 版本缺失与 v2 都拒绝：未带版本不能默认当 v1 兼容
        for payload in (
            {"api_version": "2"},
            {},  # 未带版本
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(ValidationError):
                    scoring.ScoreEnvelope.model_validate(
                        {
                            "model": {"id": "m", "version": "v"},
                            "image_url": "u",
                            "result": {},
                            **payload,
                        }
                    )
                with self.assertRaises(ValidationError):
                    scoring.Readiness.model_validate(
                        {
                            "ready": True,
                            "model": {"id": "m", "version": "v"},
                            **payload,
                        }
                    )

    def test_blank_model_id_rejected(self):
        with self.assertRaises(ValidationError):
            scoring.ModelIdentity(id=" ", version="v1")

    def test_readiness_schema(self):
        r = scoring.Readiness(
            api_version="1",
            ready=False,
            model=scoring.ModelIdentity(id="m", version="v"),
            in_flight=3,
            detail="未就绪",
        )
        self.assertEqual(r.api_version, "1")
        self.assertEqual(r.in_flight, 3)
        self.assertEqual(r.detail, "未就绪")


if __name__ == "__main__":
    unittest.main()
