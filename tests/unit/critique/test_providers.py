"""评语生成模型调用适配器单测：思考参数映射、图片编码、响应解析与脱敏。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from app.critique import config as cc
from app.critique import providers
from app.scoring.models import ScoreResult


class CritiqueProvidersTest(unittest.TestCase):
    def test_thinking_params_per_provider(self) -> None:
        self.assertEqual(
            providers.build_thinking_params(
                {"slot": "doubao", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                 "model": "doubao-seed-2-1-pro-260915", "thinking_level": "off"}
            ),
            {"thinking": {"type": "disabled"}},
        )
        self.assertEqual(
            providers.build_thinking_params(
                {"slot": "doubao", "base_url": "https://ark.cn-beijing.volces.com/api/v3",
                 "model": "doubao-seed-2-1-pro-260915", "thinking_level": "high"}
            ),
            {"reasoning_effort": "high"},
        )
        self.assertEqual(
            providers.build_thinking_params(
                {"slot": "gpt", "base_url": "https://api.nonelinear.com.cn/v1",
                 "model": "gpt-6.2-astra", "thinking_level": "off"}
            ),
            {"reasoning_effort": "none"},
        )
        self.assertEqual(
            providers.build_thinking_params(
                {"slot": "gemini", "base_url": "https://api.nonelinear.com.cn/v1",
                 "model": "gemini-4-neon", "thinking_level": "off"}
            ),
            {"reasoning_effort": "low"},
        )
        self.assertEqual(
            providers.build_thinking_params(
                {"slot": "gemini", "base_url": "https://api.nonelinear.com.cn/v1",
                 "model": "gemini-4-neon", "thinking_level": "medium"}
            ),
            {"reasoning_effort": "medium"},
        )

    def test_prepare_image_and_chat_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "big.png"
            Image.new("RGBA", (2000, 1000), (120, 80, 40, 255)).save(img_path)
            data_url = providers.prepare_image_data_url(img_path, max_edge=512)
            self.assertTrue(data_url.startswith("data:image/jpeg;base64,"))

        cfg = cc.load_slot("doubao")
        payload = providers.build_chat_payload(cfg, image_data_url="data:image/jpeg;base64,AAA")
        self.assertEqual(payload["model"], "doubao-seed-2-1-pro-260915")
        self.assertEqual(payload["messages"][0]["role"], "system")
        self.assertEqual(payload["messages"][1]["content"][1]["image_url"]["url"], "data:image/jpeg;base64,AAA")

        self_cfg = cc.load_slot("self")
        self_payload = providers.build_chat_payload(self_cfg, image_data_url="data:image/jpeg;base64,AAA")
        self.assertEqual(len(self_payload["messages"]), 1)
        self.assertEqual(self_payload["messages"][0]["role"], "user")

    def test_extract_response_variants_and_length_exhaustion(self) -> None:
        md, reasoning, usage = providers.extract_response(
            {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": "## 整体评价\n画面扎实",
                            "reasoning_content": "先观察构图",
                        },
                    }
                ],
                "usage": {"total_tokens": 120},
            }
        )
        self.assertIn("画面扎实", md)
        self.assertEqual(reasoning, "先观察构图")
        self.assertEqual(usage["total_tokens"], 120)

        md2, _, _ = providers.extract_response(
            {
                "choices": [
                    {"finish_reason": "stop", "message": {"content": [{"type": "text", "text": "行1"}]}}
                ]
            }
        )
        self.assertEqual(md2, "行1")

        with self.assertRaises(providers.CritiqueProviderError) as ctx:
            providers.extract_response(
                {"choices": [{"finish_reason": "length", "message": {"content": None}}]}
            )
        self.assertIn("max_tokens", str(ctx.exception))

    def test_self_slot_commentary_with_local_scorer_and_redaction(self) -> None:
        self.assertEqual(
            providers.commentary_endpoint("http://47.108.67.130:8000/"),
            "http://47.108.67.130:8000/api/creation/commentary",
        )
        self.assertEqual(
            providers.commentary_endpoint("http://47.108.67.130:8000/api/creation/commentary"),
            "http://47.108.67.130:8000/api/creation/commentary",
        )
        self.assertEqual(
            providers.commentary_endpoint("http://47.108.67.130:8000/api/critique/commentary"),
            "http://47.108.67.130:8000/api/creation/commentary",
        )
        self.assertEqual(
            providers.commentary_endpoint(
                "http://47.108.67.130:8000/api/creation/commentary", templates=True
            ),
            "http://47.108.67.130:8000/api/creation/commentary/templates",
        )

        # 未配 API Key 报错
        with mock.patch.dict(os.environ, {"CRITIQUE_SELF_API_KEY": ""}):
            with self.assertRaises(providers.CritiqueProviderError) as ctx:
                providers.generate_critique(cc.load_slot("self"), Path("unused.jpg"))
            self.assertIn("API Key", str(ctx.exception))

        # 数值分（CLIP 模型）-> multipart 传 score + Bearer Header
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "art.png"
            Image.new("RGB", (128, 128), (100, 120, 140)).save(img_path)
            cfg = dict(cc.load_slot("self"))
            cfg["api_key"] = "self-secret-key-9999"
            cfg["template_id"] = "8"
            cfg["province"] = "重庆"
            cfg["thinking_level"] = "disabled"

            clip_score = ScoreResult(
                status="ready", image_url="", comment="", score_total=83.4, score_label="80-84", grade="良好"
            )
            ok_resp = mock.MagicMock()
            ok_resp.status_code = 200
            ok_resp.json.return_value = {
                "success": True,
                "model": "doubao-seed-2-1-pro-260915",
                "thinking": "disabled",
                "template": {"id": 8, "code": "clinical_diagnosis", "name": "临床诊断"},
                "full_text": "**80-84分（良好档）**\n\n## 画面分析\n造型扎实",
                "elapsed_ms": 1200,
            }
            with mock.patch("app.scoring.service.score_image", return_value=clip_score), \
                    mock.patch("app.critique.providers.requests.post", return_value=ok_resp) as post_mock:
                out = providers.generate_critique(cfg, img_path)
            self.assertIn("80-84分", out["content_md"])
            self.assertEqual(out["usage"]["scorer_score_label"], "80-84")
            self.assertNotIn("scorer_score_total", out["usage"])
            self.assertEqual(out["usage"]["template_name"], "临床诊断")
            call_kwargs = post_mock.call_args.kwargs
            self.assertEqual(call_kwargs["headers"]["Authorization"], "Bearer self-secret-key-9999")
            self.assertEqual(call_kwargs["data"]["score_band"], "80-84")
            self.assertNotIn("score", call_kwargs["data"])
            self.assertEqual(call_kwargs["data"]["template_id"], "8")
            self.assertEqual(call_kwargs["data"]["province"], "重庆")
            self.assertEqual(call_kwargs["data"]["thinking"], "disabled")
            self.assertEqual(call_kwargs["data"]["stream"], "false")

            # 八档无点分（SigLIP2）与「50以下」归一 -> score_band
            band_score = ScoreResult(
                status="ready", image_url="", comment="", score_total=None, score_label="50以下", grade=""
            )
            with mock.patch("app.scoring.service.score_image", return_value=band_score), \
                    mock.patch("app.critique.providers.requests.post", return_value=ok_resp) as post_mock2:
                providers.generate_critique(cfg, img_path)
            self.assertEqual(post_mock2.call_args.kwargs["data"]["score_band"], "0-49")
            self.assertNotIn("score", post_mock2.call_args.kwargs["data"])

            # 若仅返回 score_total 无 label，也自动折算为分数档，不传具体点分
            total_only = ScoreResult(
                status="ready", image_url="", comment="", score_total=87.6, score_label="", grade="优秀"
            )
            with mock.patch("app.scoring.service.score_image", return_value=total_only), \
                    mock.patch("app.critique.providers.requests.post", return_value=ok_resp) as post_mock3:
                providers.generate_critique(cfg, img_path)
            self.assertEqual(post_mock3.call_args.kwargs["data"]["score_band"], "85-89")
            self.assertNotIn("score", post_mock3.call_args.kwargs["data"])

            # 自研连通性探测调用 /templates 并附带本地评分服务健康态
            tpl_resp = mock.MagicMock()
            tpl_resp.status_code = 200
            tpl_resp.json.return_value = {
                "success": True,
                "default_model": "doubao-seed-2-1-pro-260915",
                "templates": [{"id": i} for i in range(1, 21)],
            }
            with mock.patch("app.critique.providers.requests.get", return_value=tpl_resp) as get_mock, \
                    mock.patch("app.scoring.service.health", return_value={"ok": True, "detail": "就绪"}):
                probe = providers.test_connection(cfg)
            self.assertTrue(probe["ok"])
            self.assertIn("20 套", probe["sample_reply"])
            self.assertIn("本地评分服务就绪", probe["sample_reply"])
            self.assertTrue(get_mock.call_args.args[0].endswith("/api/creation/commentary/templates"))

        fake_resp = mock.MagicMock()
        fake_resp.status_code = 401
        fake_resp.json.return_value = {"error": {"message": "invalid Bearer secret-tok-12345"}}
        with mock.patch.dict(os.environ, {"CRITIQUE_DOUBAO_API_KEY": "secret-tok-12345"}):
            with mock.patch("app.critique.providers.requests.post", return_value=fake_resp):
                with self.assertRaises(providers.CritiqueProviderError) as err:
                    providers.test_connection(cc.load_slot("doubao"))
        self.assertNotIn("secret-tok-12345", str(err.exception))
        self.assertIn("***", str(err.exception))


if __name__ == "__main__":
    unittest.main()
