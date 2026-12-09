"""app.scoring.preflight.run_preflight：委托 service.health 的就绪口径。

预检必须复用平台的模型身份校验（固化端点 A@v1 vs 实际 B@v2 应报未就绪），
返回字段保持旧信封 {ok, detail, model}，不泄漏内部 health 的其他键。
"""

from __future__ import annotations

import unittest
from unittest import mock

from app.scoring import endpoints, preflight, service
from contracts.scoring import ModelIdentity


class PreflightTests(unittest.TestCase):
    def test_ready_report_reduces_to_three_fields(self):
        report = {
            "mode": "service",
            "url": "http://scorer:8011",
            "ok": True,
            "detail": "就绪",
            "model": {"id": "art-score-clip", "version": "sha256:abc"},
            "in_flight": 2,
        }
        with mock.patch.object(service, "health", return_value=report):
            out = preflight.run_preflight()
        self.assertEqual(
            out,
            {
                "ok": True,
                "detail": "就绪",
                "model": {"id": "art-score-clip", "version": "sha256:abc"},
            },
        )

    def test_pinned_identity_mismatch_reports_not_ready(self):
        # 固化端点期待 A@v1，候选就绪报 B@v2：health 层判未就绪，
        # 预检必须同样报 not ready 而不是裸 ready=True
        endpoint = endpoints.Endpoint(
            service_url="http://scorer:8011",
            model_id="model-a",
            model_version="v1",
        )
        readiness = endpoints.Readiness(
            api_version="1",
            ready=True,
            detail="",
            model=ModelIdentity(id="model-b", version="v2"),
            in_flight=0,
        )
        with mock.patch.object(
            endpoints, "active_endpoint", return_value=endpoint
        ), mock.patch.object(
            endpoints, "fetch_readiness", return_value=readiness
        ):
            out = preflight.run_preflight()
        self.assertFalse(out["ok"])
        self.assertIn("模型身份不符", out["detail"])
        self.assertEqual(out["model"], {"id": "model-b", "version": "v2"})

    def test_config_failure_has_empty_model(self):
        report = {
            "mode": "service",
            "url": "",
            "ok": False,
            "detail": "评分服务端点路径不是文件: /x",
        }
        with mock.patch.object(service, "health", return_value=report):
            out = preflight.run_preflight()
        self.assertFalse(out["ok"])
        self.assertEqual(out["model"], {})
        self.assertIn("detail", out)


if __name__ == "__main__":
    unittest.main()
