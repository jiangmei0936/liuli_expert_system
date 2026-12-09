"""scorer HTTP API 测试：生命周期、就绪、并发闸门、错误映射、鉴权。

假 backend 注入 create_app；不加载真实模型/权重。
"""

from __future__ import annotations

import io
import os
import unittest
from unittest import mock

from fastapi.testclient import TestClient

from contracts.scoring import ModelIdentity
from services.scorer import api


class FakeBackend:
    identity = ModelIdentity(id="fake-model", version="fake-v1")

    def __init__(self):
        self.load_calls = 0
        self.eval_calls = 0
        self.close_calls = 0
        self.requests = []

    def load(self):
        self.load_calls += 1

    def evaluate(self, raw, *, filename, user_id):
        self.eval_calls += 1
        self.requests.append(
            {"raw": raw, "filename": filename, "user_id": user_id}
        )
        return "", {
            "success": True,
            "data": {"metadata": {}, "score": {"total": 90}},
        }

    def close(self):
        self.close_calls += 1


def _png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    return buf.getvalue()


class ApiLifecycleTests(unittest.TestCase):
    def test_backend_constructed_once_across_requests(self):
        backend = FakeBackend()
        with TestClient(api.create_app(lambda: backend)) as client:
            for _ in range(2):
                r = client.post(
                    "/v1/score",
                    files={"file": ("a.png", _png_bytes(), "image/png")},
                    data={"user_id": "u1"},
                )
                self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(backend.load_calls, 1)
        self.assertEqual(backend.eval_calls, 2)
        self.assertEqual(backend.close_calls, 1)
        self.assertEqual(backend.requests[0]["user_id"], "u1")
        body = r.json()
        self.assertEqual(body["api_version"], "1")
        # 引擎采纳后端自报身份，信封与溯源都用它
        self.assertEqual(
            body["model"], {"id": "fake-model", "version": "fake-v1"}
        )
        self.assertEqual(body["image_url"], "")
        self.assertEqual(
            body["result"]["data"]["metadata"]["scoring_backend_id"],
            "fake-model",
        )
        self.assertEqual(
            body["result"]["data"]["metadata"]["scoring_backend_version"],
            "fake-v1",
        )

    def test_unready_when_load_fails(self):
        def bad_factory():
            b = FakeBackend()
            b.load = lambda: (_ for _ in ()).throw(RuntimeError("no creds"))
            return b

        with TestClient(
            api.create_app(bad_factory), raise_server_exceptions=False
        ) as c:
            r = c.get("/v1/ready")
            self.assertEqual(r.status_code, 503)
            detail = r.json()
            self.assertFalse(detail["ready"])
            self.assertIn("no creds", detail["detail"])
            # liveness 仍通
            self.assertEqual(c.get("/v1/health").status_code, 200)
            s = c.post(
                "/v1/score",
                files={"file": ("a.png", _png_bytes(), "image/png")},
                data={"user_id": "u"},
            )
            self.assertEqual(s.status_code, 503)

    def test_invalid_and_empty_image_4xx(self):
        with TestClient(api.create_app(lambda: FakeBackend())) as c:
            r = c.post(
                "/v1/score",
                files={"file": ("a.bin", b"", "application/octet-stream")},
                data={"user_id": "u"},
            )
            self.assertIn(r.status_code, (400, 422))
            r = c.post(
                "/v1/score",
                files={"file": ("a.png", b"not-an-image", "image/png")},
                data={"user_id": "u"},
            )
            self.assertIn(r.status_code, (400, 422))

    def test_oversize_413(self):
        with TestClient(api.create_app(lambda: FakeBackend())) as c:
            big = b"\x89PNG\r\n\x1a\n" + b"0" * (api._MAX_UPLOAD_BYTES + 1)
            r = c.post(
                "/v1/score",
                files={"file": ("a.png", big, "image/png")},
                data={"user_id": "u"},
            )
            self.assertEqual(r.status_code, 413)

    def test_provider_error_503_scrubbed(self):
        class Bad(FakeBackend):
            def evaluate(self, raw, **kw):
                raise RuntimeError("upstream key sk-SECRET123 timed out")

        with mock.patch.dict(
            os.environ, {"BR_PARTIAL_API_KEY": "sk-SECRET123"}
        ), TestClient(
            api.create_app(lambda: Bad()), raise_server_exceptions=False
        ) as c:
            r = c.post(
                "/v1/score",
                files={"file": ("a.png", _png_bytes(), "image/png")},
                data={"user_id": "u"},
            )
            self.assertEqual(r.status_code, 503)
            self.assertNotIn("sk-SECRET123", r.text)

    def test_busy_returns_429(self):
        class Busy(FakeBackend):
            def evaluate(self, raw, **kw):
                from services.scorer.engine import BackendBusy

                raise BackendBusy("full")

        with TestClient(
            api.create_app(lambda: Busy()), raise_server_exceptions=False
        ) as c:
            r = c.post(
                "/v1/score",
                files={"file": ("a.png", _png_bytes(), "image/png")},
                data={"user_id": "u"},
            )
            self.assertEqual(r.status_code, 429)

    def test_token_auth(self):
        with mock.patch.dict(os.environ, {"SCORER_API_TOKEN": "tok"}):
            with TestClient(api.create_app(lambda: FakeBackend())) as c:
                # /v1/ready 也要求 Bearer；/v1/health 保持公开
                self.assertEqual(c.get("/v1/ready").status_code, 401)
                self.assertEqual(
                    c.get(
                        "/v1/ready",
                        headers={"Authorization": "Bearer wrong"},
                    ).status_code,
                    401,
                )
                ready = c.get(
                    "/v1/ready", headers={"Authorization": "Bearer tok"}
                )
                self.assertEqual(ready.status_code, 200, ready.text)
                self.assertTrue(ready.json()["ready"])
                health = c.get("/v1/health")
                self.assertEqual(health.status_code, 200, health.text)

                r = c.post(
                    "/v1/score",
                    files={"file": ("a.png", _png_bytes(), "image/png")},
                    data={"user_id": "u"},
                )
                self.assertEqual(r.status_code, 401)
                r = c.post(
                    "/v1/score",
                    files={"file": ("a.png", _png_bytes(), "image/png")},
                    data={"user_id": "u"},
                    headers={"Authorization": "Bearer tok"},
                )
                self.assertEqual(r.status_code, 200, r.text)


if __name__ == "__main__":
    unittest.main()
