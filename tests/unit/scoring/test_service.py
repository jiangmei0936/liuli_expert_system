"""平台侧 scorer HTTP 客户端测试：multipart 传字节、错误码/超时保留、契约校验。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from app.scoring import endpoints, service
from app.scoring.models import ArtEvalError, ScoreResult
from tests.unit.support import READY_RESULT

_ENDPOINT = endpoints.Endpoint(
    service_url="http://scorer.test:8011",
    model_id="art-score-clip",
    model_version="sha256:fakever",
)

_ENV = {
    "SCORING_SERVICE_URL": "http://scorer.test:8011",
    "SCORING_SERVICE_TOKEN": "sek",
    "SCORING_SERVICE_TIMEOUT": "321",
}


def _envelope(result=None, **extra):
    payload = {
        "api_version": "1",
        "model": {"id": "art-score-clip", "version": "sha256:fakever"},
        "image_url": "https://oss.example/x.jpg",
        "result": READY_RESULT if result is None else result,
    }
    payload.update(extra)
    return payload


def _resp(status=200, json_body=None, text=""):
    r = mock.Mock()
    r.status_code = status
    if json_body is not None:
        r.json = lambda: json_body
    else:
        r.json = mock.Mock(side_effect=ValueError("no json"))
    r.text = text
    return r


class ScoreImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image = Path(self.tmp.name) / "pic.png"
        self.image.write_bytes(b"\x89PNGfake")
        env = mock.patch.dict(os.environ, _ENV)
        env.start()
        self.addCleanup(env.stop)
        for target, value in (
            ("bootstrap_env", lambda **kw: None),
            ("active_endpoint", lambda: _ENDPOINT),
        ):
            p = (
                mock.patch.object(service, target, value)
                if target == "bootstrap_env"
                else mock.patch.object(service.endpoints, target, value)
            )
            p.start()
            self.addCleanup(p.stop)

    def test_posts_file_bytes_with_fields_and_auth(self):
        captured = {}

        def fake_post(url, **kw):
            captured["url"] = url
            captured.update(kw)
            return _resp(json_body=_envelope())

        with mock.patch.object(service.requests, "post", side_effect=fake_post):
            result = service.score_image(self.image, user_id="u7")

        self.assertIsInstance(result, ScoreResult)
        self.assertEqual(captured["url"], "http://scorer.test:8011/v1/score")
        # 字节而非路径：上传内容里没有本地路径
        files = captured["files"]["file"]
        self.assertEqual(files[0], "pic.png")
        self.assertEqual(files[1], b"\x89PNGfake")
        self.assertNotIn(str(self.image), repr(captured["files"]))
        # 本地原生评分：表单只有 user_id，不发 prompt/province
        self.assertEqual(captured["data"], {"user_id": "u7"})
        self.assertEqual(captured["timeout"], (5.0, 321.0))
        self.assertEqual(captured["headers"]["Authorization"], "Bearer sek")
        self.assertFalse(captured["allow_redirects"])

    def test_no_prompt_or_province_fields(self):
        captured = {}

        def fake_post(url, **kw):
            captured.update(kw)
            return _resp(json_body=_envelope())

        with mock.patch.object(
            service.requests, "post", side_effect=fake_post
        ):
            service.score_image(self.image, user_id="u1")
        self.assertNotIn("prompt", captured["data"])
        self.assertNotIn("province", captured["data"])

    def test_http_error_status_preserved_for_retry(self):
        for status in (429, 502, 503):
            with self.subTest(status=status):
                r = _resp(status=status, json_body={"detail": "上游超时"})
                with mock.patch.object(service.requests, "post", return_value=r):
                    with self.assertRaises(ArtEvalError) as cm:
                        service.score_image(self.image, user_id="u1")
                self.assertIn(str(status), str(cm.exception))

    def test_non_dict_json_error_body_safe(self):
        # 503/429 的 JSON 体是 list/str/null 时也必须落到 ArtEvalError，
        # 不能 AttributeError 绕过重试分类
        for body in (["a", "b"], "plain string", None, 42):
            with self.subTest(body=body):
                r = _resp(status=503, json_body=body)
                with mock.patch.object(service.requests, "post", return_value=r):
                    with self.assertRaises(ArtEvalError) as cm:
                        service.score_image(self.image, user_id="u1")
                self.assertIn("503", str(cm.exception))

    def test_provenance_injected_when_metadata_missing(self):
        # 无 metadata 的合规评分卡也拿后端身份；score/model_version 不改
        result = {"success": True, "data": {"score": {"total": 88}}}
        body = _envelope(result=result)
        with mock.patch.object(
            service.requests, "post", return_value=_resp(json_body=body)
        ):
            env = service.request_score(self.image, user_id="u1")
        meta = env.result["data"]["metadata"]
        self.assertEqual(meta["scoring_backend_id"], "art-score-clip")
        self.assertEqual(meta["scoring_backend_version"], "sha256:fakever")
        self.assertEqual(env.result["data"]["score"]["total"], 88)

    def test_timeout_raises_art_eval_error(self):
        with mock.patch.object(
            service.requests,
            "post",
            side_effect=requests.Timeout("read timed out"),
        ):
            with self.assertRaises(ArtEvalError) as cm:
                service.score_image(self.image, user_id="u1")
        self.assertIn("timeout", str(cm.exception).lower())

    def test_connection_error_raises(self):
        with mock.patch.object(
            service.requests,
            "post",
            side_effect=requests.ConnectionError("refused"),
        ):
            with self.assertRaises(ArtEvalError) as cm:
                service.score_image(self.image, user_id="u1")
        self.assertIn("connection", str(cm.exception))

    def test_malformed_envelope_rejected(self):
        with mock.patch.object(
            service.requests, "post", return_value=_resp(json_body={"ok": 1})
        ):
            with self.assertRaises(ArtEvalError) as cm:
                service.score_image(self.image, user_id="u1")
        self.assertIn("协议不符", str(cm.exception))

    def test_identity_mismatch_rejected(self):
        body = _envelope()
        body["model"] = {"id": "other", "version": "v2"}
        with mock.patch.object(
            service.requests, "post", return_value=_resp(json_body=body)
        ):
            with self.assertRaises(ArtEvalError) as cm:
                service.score_image(self.image, user_id="u1")
        self.assertIn("身份不符", str(cm.exception))

    def test_unpinned_endpoint_accepts_validated_contract(self):
        ep = endpoints.Endpoint(
            service_url="http://scorer.test:8011", model_id=None, model_version=None
        )
        with mock.patch.object(service.endpoints, "active_endpoint", return_value=ep):
            body = _envelope()
            body["model"] = {"id": "other", "version": "v9"}
            with mock.patch.object(
                service.requests, "post", return_value=_resp(json_body=body)
            ):
                result = service.score_image(self.image, user_id="u1")
        self.assertEqual(result.status, "ready")

    def test_secret_in_error_detail_scrubbed(self):
        os.environ["PLAT_TEST_SECRET"] = "top-secret-value"
        try:
            r = _resp(
                status=503, json_body={"detail": "upstream key top-secret-value bad"}
            )
            with mock.patch.object(service.requests, "post", return_value=r):
                with self.assertRaises(ArtEvalError) as cm:
                    service.score_image(self.image, user_id="u1")
            self.assertNotIn("top-secret-value", str(cm.exception))
        finally:
            del os.environ["PLAT_TEST_SECRET"]


class HealthTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, _ENV)
        env.start()
        self.addCleanup(env.stop)

    def test_health_ok_with_identity(self):
        readiness = mock.Mock()
        readiness.ready = True
        readiness.model = mock.Mock()
        readiness.model.id = "art-score-clip"
        readiness.model.version = "sha256:fakever"
        readiness.model.model_dump.return_value = {
            "id": "art-score-clip",
            "version": "sha256:fakever",
        }
        readiness.in_flight = 0
        readiness.detail = ""
        with mock.patch.object(
            service.endpoints, "active_endpoint", return_value=_ENDPOINT
        ), mock.patch.object(
            service.endpoints, "fetch_readiness", return_value=readiness
        ):
            h = service.health()
        self.assertEqual(h["mode"], "service")
        self.assertTrue(h["ok"])
        self.assertEqual(h["url"], "http://scorer.test:8011")
        self.assertEqual(
            h["model"], {"id": "art-score-clip", "version": "sha256:fakever"}
        )

    def test_health_probe_failure(self):
        with mock.patch.object(
            service.endpoints, "active_endpoint", return_value=_ENDPOINT
        ), mock.patch.object(
            service.endpoints,
            "fetch_readiness",
            side_effect=endpoints.EndpointConfigError("候选评分服务未就绪"),
        ):
            h = service.health()
        self.assertFalse(h["ok"])
        self.assertIn("未就绪", h["detail"])

    def test_health_unreachable(self):
        with mock.patch.object(
            service.endpoints, "active_endpoint", return_value=_ENDPOINT
        ), mock.patch.object(
            service.endpoints,
            "fetch_readiness",
            side_effect=endpoints.EndpointConfigError("连接失败 connection"),
        ):
            h = service.health()
        self.assertFalse(h["ok"])
        self.assertIn("connection", h["detail"])

    def test_health_config_error(self):
        with mock.patch.object(
            service.endpoints,
            "active_endpoint",
            side_effect=endpoints.EndpointConfigError("broken"),
        ):
            h = service.health()
        self.assertFalse(h["ok"])
        self.assertIn("broken", h["detail"])

    def test_no_runtime_or_subprocess_fallback(self):
        src = Path(service.__file__).read_text(encoding="utf-8")
        self.assertNotIn("subprocess", src)
        self.assertNotIn("agent", dir(service))


if __name__ == "__main__":
    unittest.main()
