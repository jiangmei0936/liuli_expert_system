"""活动端点选择文件与蓝绿切换：快照、原子写入、失败保留。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from app.scoring import endpoints


class EndpointSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "cfg" / "scoring_backend.json"
        env = mock.patch.dict(
            os.environ,
            {
                "SCORING_BACKEND_FILE": str(self.file),
                "SCORING_SERVICE_URL": "http://default:8011",
                "SCORING_SERVICE_TOKEN": "tok",
            },
        )
        env.start()
        self.addCleanup(env.stop)

    def test_default_without_file(self):
        ep = endpoints.active_endpoint()
        self.assertEqual(ep.service_url, "http://default:8011")
        self.assertIsNone(ep.model_id)

    def test_auth_headers_from_token(self):
        self.assertEqual(
            endpoints.auth_headers(), {"Authorization": "Bearer tok"}
        )

    def test_malformed_file_raises_config_error(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text("{not json", encoding="utf-8")
        with self.assertRaises(endpoints.EndpointConfigError):
            endpoints.active_endpoint()

    def test_bad_schema_version_raises(self):
        # True == 1 在 Python 成立但语义不符：必须严格 int 1
        for bad_version in (99, True, "1", 1.5):
            with self.subTest(v=bad_version):
                self.file.parent.mkdir(parents=True, exist_ok=True)
                self.file.write_text(
                    json.dumps({"schema_version": bad_version}), "utf-8"
                )
                with self.assertRaises(endpoints.EndpointConfigError):
                    endpoints.active_endpoint()

    def test_missing_or_invalid_identity_raises(self):
        for mid, mver in (("", ""), (None, "v"), ("m", 123), ("  ", "v")):
            with self.subTest(mid=mid, mver=mver):
                self.file.parent.mkdir(parents=True, exist_ok=True)
                self.file.write_text(
                    json.dumps(
                        {
                            "schema_version": 1,
                            "service_url": "http://x:8011",
                            "model_id": mid,
                            "model_version": mver,
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaises(endpoints.EndpointConfigError):
                    endpoints.active_endpoint()

    def test_directory_at_config_path_is_error(self):
        # 配置路径是目录（而非文件）不得静默回退默认端点
        self.file.mkdir(parents=True)
        with self.assertRaises(endpoints.EndpointConfigError):
            endpoints.active_endpoint()

    def test_persist_failure_wraps_and_keeps_old(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "service_url": "http://old:1",
                    "model_id": "a",
                    "model_version": "b",
                }
            ),
            encoding="utf-8",
        )
        probe = self._probe_resp()
        leftovers = list(self.file.parent.glob("tmp*"))
        with mock.patch.object(endpoints.requests, "get", return_value=probe):
            with mock.patch.object(
                endpoints.os, "replace", side_effect=OSError("disk full")
            ):
                with self.assertRaises(endpoints.EndpointConfigError) as cm:
                    endpoints.switch("http://new:8011")
        self.assertIn("disk full", str(cm.exception))
        # 旧配置原样保留，临时文件已清理
        self.assertEqual(endpoints.active_endpoint().service_url, "http://old:1")
        self.assertEqual(leftovers, list(self.file.parent.glob("tmp*")))

    def test_non_dict_json_probe_error_safe(self):
        for body in (["x"], "oops", None):
            with self.subTest(body=body):
                r = self._probe_resp(status=503, body=body)
                r.text = str(body)
                with mock.patch.object(endpoints.requests, "get", return_value=r):
                    with self.assertRaises(endpoints.EndpointConfigError) as cm:
                        endpoints.switch("http://new:8011")
                self.assertIn("503", str(cm.exception))

    def test_invalid_service_url_rejected(self):
        for bad in (
            "not-a-url",
            "ftp://x:8011",
            "http://u:p@host:8011",
            "http://host/p?q=1",
            "http://host/p#frag",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(endpoints.EndpointConfigError):
                    endpoints.normalize_service_url(bad)

    def test_valid_urls(self):
        for ok in (
            "http://scorer:8011",
            "https://scorer.internal:9000/base",
            "http://localhost:8011",
            "http://127.0.0.1:8011",
        ):
            with self.subTest(ok=ok):
                self.assertTrue(
                    endpoints.normalize_service_url(ok).startswith("http")
                )

    def _ready_payload(self, mid="art-score-clip", mver="sha256:fakever"):
        return {
            "api_version": "1",
            "ready": True,
            "model": {"id": mid, "version": mver},
            "in_flight": 0,
        }

    def _probe_resp(self, status=200, body=None):
        r = mock.Mock()
        r.status_code = status
        r.json = lambda: body if body is not None else self._ready_payload()
        return r

    def test_switch_persists_candidate(self):
        probe = self._probe_resp()
        with mock.patch.object(endpoints.requests, "get", return_value=probe):
            ep = endpoints.switch("http://new-scorer:8011")
        self.assertEqual(ep.model_id, "art-score-clip")
        self.assertEqual(ep.model_version, "sha256:fakever")
        # 重新读取同一份文件 → 固化生效
        again = endpoints.active_endpoint()
        self.assertEqual(again.service_url, "http://new-scorer:8011")
        self.assertEqual(again.model_id, "art-score-clip")
        data = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertNotIn("token", data)

    def test_failed_probe_keeps_active(self):
        endpoints._write_active(
            endpoints.Endpoint(
                service_url="http://old:1", model_id="a", model_version="b"
            )
        )
        bad = self._probe_resp(status=503, body={"detail": "down"})
        with mock.patch.object(endpoints.requests, "get", return_value=bad):
            with self.assertRaises(endpoints.EndpointConfigError):
                endpoints.switch("http://new:8011")
        self.assertEqual(endpoints.active_endpoint().service_url, "http://old:1")

    def test_not_ready_candidate_rejected(self):
        body = self._ready_payload()
        body["ready"] = False
        with mock.patch.object(
            endpoints.requests, "get", return_value=self._probe_resp(body=body)
        ):
            with self.assertRaises(endpoints.EndpointConfigError):
                endpoints.switch("http://new:8011")

    def test_auth_candidate_rejected(self):
        for status in (401, 403):
            with self.subTest(status=status):
                r = self._probe_resp(status=status, body={})
                with mock.patch.object(endpoints.requests, "get", return_value=r):
                    with self.assertRaises(endpoints.EndpointConfigError):
                        endpoints.switch("http://new:8011")

    def test_unreachable_candidate(self):
        with mock.patch.object(
            endpoints.requests,
            "get",
            side_effect=requests.ConnectionError("down"),
        ):
            with self.assertRaises(endpoints.EndpointConfigError) as cm:
                endpoints.switch("http://new:8011")
        self.assertIn("connection", str(cm.exception))

    def test_probe_sends_auth_no_redirects(self):
        captured = {}

        def fake_get(url, **kw):
            captured.update(kw)
            return self._probe_resp()

        with mock.patch.object(endpoints.requests, "get", side_effect=fake_get):
            endpoints.switch("http://new:8011")
        self.assertEqual(captured["headers"]["Authorization"], "Bearer tok")
        self.assertFalse(captured["allow_redirects"])


if __name__ == "__main__":
    unittest.main()
