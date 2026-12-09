"""真实 HTTP 边界的蓝绿切换集成测试。

两个本机回环 uvicorn 实例跑真实 scorer FastAPI app（注入假后端，无
provider/OSS/模型）。在途评分阻塞期间切换端点：新请求走 B，在途请求仍
拿到 A 的结果——验证快照语义、契约与后端复用。
"""

from __future__ import annotations

import io
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import uvicorn

from app.scoring import endpoints, service
from services.scorer import api


def _png_bytes() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="PNG")
    return buf.getvalue()


class _Backend:
    """假评分后端：可阻塞的 evaluate + 生命周期计数。"""

    def __init__(self, url: str):
        self.url = url
        self.loads = 0
        self.closes = 0
        self.evals = 0
        self.entered = threading.Event()
        self.release = threading.Event()

    def load(self):
        self.loads += 1

    def evaluate(self, raw, **kw):
        self.evals += 1
        self.entered.set()
        self.release.wait(timeout=30)
        return self.url, {
            "success": True,
            "data": {"score": {"total": 91}, "metadata": {}},
        }

    def close(self):
        self.closes += 1


class _Server:
    """线程内 uvicorn：端口 0 自动分配，bounded 等待 ready。"""

    def __init__(self, app):
        config = uvicorn.Config(
            app, host="127.0.0.1", port=0, log_level="error", timeout_graceful_shutdown=2
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.time() + 15
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("测试服务启动超时")
            time.sleep(0.02)
        sock = self.server.servers[0].sockets[0]
        self.url = f"http://127.0.0.1:{sock.getsockname()[1]}"

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=15)


class HotSwapIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = Path(self.tmp.name) / "scoring_backend.json"
        self.image = Path(self.tmp.name) / "p.png"
        self.image.write_bytes(_png_bytes())
        self.servers = []

    def _start(self, model_id: str, backend) -> str:
        with mock.patch.dict(os.environ, {"SCORER_MODEL_ID": model_id}):
            app = api.create_app(lambda: backend)
        srv = _Server(app)
        self.servers.append(srv)
        return srv.url

    def tearDown(self):
        for srv in self.servers:
            srv.stop()

    def test_in_flight_keeps_snapshot_across_switch(self):
        backend_a = _Backend("https://oss.example/a.jpg")
        backend_b = _Backend("https://oss.example/b.jpg")
        env_patch = mock.patch.dict(
            os.environ,
            {
                "SCORING_BACKEND_FILE": str(self.cfg),
                "SCORING_SERVICE_TOKEN": "tok",
                "SCORER_API_TOKEN": "tok",
                "SCORING_SERVICE_TIMEOUT": "60",
            },
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        url_a = self._start("svc-a", backend_a)
        url_b = self._start("svc-b", backend_b)
        with mock.patch.dict(os.environ, {"SCORING_SERVICE_URL": url_a}):
            # 默认端点=A（未固化身份）；在途请求阻塞在 A 的 evaluate 里
            outcome = {}

            def score_a():
                outcome["a"] = service.request_score(self.image, user_id="u")

            t = threading.Thread(target=score_a, daemon=True)
            t.start()
            self.assertTrue(backend_a.entered.wait(timeout=10))
            # 切到 B：走真实 /v1/ready 探测 + 原子落盘
            ep = endpoints.switch(url_b)
            self.assertEqual(ep.model_id, "svc-b")
            # 新请求立刻走 B
            env_b = service.request_score(self.image, user_id="u")
            backend_a.release.set()
            t.join(timeout=15)
            self.assertIn("a", outcome)
            env_a = outcome["a"]

        # 在途请求拿着调用起点的快照返回 A 的结果
        self.assertEqual(env_a.model.id, "svc-a")
        self.assertEqual(env_a.image_url, "https://oss.example/a.jpg")
        self.assertEqual(env_b.model.id, "svc-b")
        # 固化文件是 B
        self.assertEqual(endpoints.active_endpoint().service_url, url_b)
        self.assertEqual(endpoints.active_endpoint().model_id, "svc-b")
        self.assertEqual(backend_b.evals, 1)
        # 服务关停后每个后端 load/close 各一次（复用，不逐请求重建）
        for srv in self.servers:
            srv.stop()
        self.servers.clear()
        self.assertEqual(backend_a.loads, 1)
        self.assertEqual(backend_b.loads, 1)
        self.assertEqual(backend_a.closes, 1)
        self.assertEqual(backend_b.closes, 1)


if __name__ == "__main__":
    unittest.main()
