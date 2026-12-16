"""评语生成板块端到端路由单测：鉴权隔离、后台配置、并发生成、重试、反馈与数据隔离。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import app.config as cfg_mod
import app.critique.service as critique_service
import app.db as dbm
from app import auth
from app.critique import providers, storage
from app.critique.routes import admin_router, router


def _png_bytes(color=(90, 120, 150)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 128), color).save(buf, format="PNG")
    return buf.getvalue()


def _make_app() -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.include_router(admin_router)
    return app


class CritiqueRoutesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        self.orig_db = dbm.DB_PATH
        self.orig_data_dir = cfg_mod.DATA_DIR
        self.orig_service_data_dir = critique_service.DATA_DIR

        dbm.DB_PATH = self.tmp_path / "app.db"
        cfg_mod.DATA_DIR = self.tmp_path
        critique_service.DATA_DIR = self.tmp_path
        self.cfg_file = self.tmp_path / "config" / "critique_models.json"

        self.env_patch = mock.patch.dict(
            os.environ,
            {
                "ADMIN_USERNAMES": "admin",
                "ADMIN_PASSWORD": "admin-password-123",
                "CRITIQUE_CONFIG_FILE": str(self.cfg_file),
                "CRITIQUE_DOUBAO_API_KEY": "doubao-secret-9999",
                "CRITIQUE_NONELINEAR_API_KEY": "nonelinear-secret-8888",
            },
            clear=False,
        )
        self.env_patch.start()
        dbm.init_db()
        auth.bootstrap_admins()
        auth.create_account("expert_a", "pass123456")
        auth.create_account("expert_b", "pass123456")

        _, admin_tok = auth.login_admin("admin", "admin-password-123")
        _, tok_a = auth.login_user("expert_a", "pass123456")
        _, tok_b = auth.login_user("expert_b", "pass123456")

        app = _make_app()
        self.anon = TestClient(app)
        self.admin_client = TestClient(app, cookies={cfg_mod.ADMIN_COOKIE_NAME: admin_tok})
        self.user_a = TestClient(app, cookies={cfg_mod.COOKIE_NAME: tok_a})
        self.user_b = TestClient(app, cookies={cfg_mod.COOKIE_NAME: tok_b})

    def tearDown(self) -> None:
        self.env_patch.stop()
        dbm.DB_PATH = self.orig_db
        cfg_mod.DATA_DIR = self.orig_data_dir
        critique_service.DATA_DIR = self.orig_service_data_dir
        self.tmp.cleanup()

    def test_auth_isolation_between_admin_and_expert(self) -> None:
        self.assertEqual(self.anon.get("/api/critique/models").status_code, 401)
        self.assertEqual(self.anon.get("/api/admin/critique/models").status_code, 401)
        self.assertEqual(self.user_a.get("/api/admin/critique/models").status_code, 401)
        self.assertEqual(self.admin_client.get("/api/critique/models").status_code, 401)

    def test_admin_config_update_and_connectivity_test(self) -> None:
        r = self.admin_client.get("/api/admin/critique/models")
        self.assertEqual(r.status_code, 200)
        models = {m["slot"]: m for m in r.json()["models"]}
        self.assertTrue(models["doubao"]["ready"])
        self.assertTrue(models["gpt"]["ready"])
        self.assertTrue(models["gemini"]["ready"])
        self.assertTrue(models["self"]["enabled"])
        self.assertFalse(models["self"]["ready"])
        self.assertFalse(models["self"]["needs_prompt"])
        self.assertNotIn("doubao-secret-9999", r.text)

        upd_self = self.admin_client.put(
            "/api/admin/critique/models/self",
            json={
                "api_key": "self-key-secret-7777",
                "template_id": "8",
                "province": "重庆",
                "thinking_level": "disabled",
                "include_score": True,
            },
        )
        self.assertEqual(upd_self.status_code, 200)
        self.assertTrue(upd_self.json()["model"]["ready"])
        self.assertEqual(upd_self.json()["model"]["template_id"], "8")
        self.assertEqual(upd_self.json()["model"]["province"], "重庆")
        self.assertNotIn("self-key-secret-7777", upd_self.text)

        upd = self.admin_client.put(
            "/api/admin/critique/models/gpt",
            json={
                "model": "gpt-6.3-astra",
                "thinking_level": "high",
                "default_prompt": "# 定制评语模板",
            },
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["model"]["model"], "gpt-6.3-astra")
        self.assertEqual(upd.json()["model"]["thinking_level"], "high")

        with mock.patch(
            "app.critique.providers.test_connection",
            return_value={
                "ok": True,
                "model": "doubao-seed-2-1-pro-260915",
                "latency_ms": 120,
                "sample_reply": "OK",
            },
        ):
            tested = self.admin_client.post("/api/admin/critique/models/doubao/test")
            self.assertEqual(tested.status_code, 200)
            self.assertTrue(tested.json()["ok"])

    def test_full_generation_retry_feedback_history_and_isolation(self) -> None:
        m_resp = self.user_a.get("/api/critique/models")
        self.assertEqual(m_resp.status_code, 200)
        slots = [m["slot"] for m in m_resp.json()["models"]]
        self.assertEqual(slots, ["doubao", "gpt", "gemini", "self"])
        by_m = {m["slot"]: m for m in m_resp.json()["models"]}
        self.assertFalse(by_m["self"]["ready"])
        self.assertNotIn("api_key", m_resp.text)
        self.assertNotIn("default_prompt", m_resp.text)

        calls = {"gpt": 0}

        def fake_generate(slot_cfg, image_path):
            if slot_cfg["slot"] == "doubao":
                return {
                    "content_md": "## 整体评价\n- 造型准确",
                    "reasoning_text": "豆包思考",
                    "usage": {"total_tokens": 50},
                    "latency_ms": 420,
                }
            calls["gpt"] += 1
            if calls["gpt"] == 1:
                raise providers.CritiqueProviderError("模拟 GPT 偶发超时")
            return {
                "content_md": "## GPT 评语\n构图均衡",
                "reasoning_text": "",
                "usage": {"total_tokens": 60},
                "latency_ms": 510,
            }

        with mock.patch("app.critique.providers.generate_critique", side_effect=fake_generate):
            resp = self.user_a.post(
                "/api/critique/tasks",
                files={"file": ("sketch.png", _png_bytes(), "image/png")},
                data={"slots": json.dumps(["doubao", "gpt"])},
            )
            self.assertEqual(resp.status_code, 200)
            task_id = resp.json()["task"]["id"]

            task = None
            for _ in range(40):
                poll = self.user_a.get(f"/api/critique/tasks/{task_id}")
                self.assertEqual(poll.status_code, 200)
                task = poll.json()["task"]
                if task["status"] != "running":
                    break
                time.sleep(0.05)

            self.assertEqual(task["status"], "partial")
            by_slot = {r["slot"]: r for r in task["results"]}
            self.assertEqual(by_slot["doubao"]["status"], "done")
            self.assertIn("造型准确", by_slot["doubao"]["content_md"])
            self.assertEqual(by_slot["gpt"]["status"], "failed")

            retry_resp = self.user_a.post(f"/api/critique/tasks/{task_id}/retry/gpt")
            self.assertEqual(retry_resp.status_code, 200)
            for _ in range(40):
                task = self.user_a.get(f"/api/critique/tasks/{task_id}").json()["task"]
                if task["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(task["status"], "done")

        by_slot = {r["slot"]: r for r in task["results"]}
        doubao_res_id = by_slot["doubao"]["id"]

        fb = self.user_a.post(
            f"/api/critique/results/{doubao_res_id}/feedback",
            json={"vote": "up", "note": "结构点评到位"},
        )
        self.assertEqual(fb.status_code, 200)
        self.assertEqual(fb.json()["result"]["feedback_vote"], "up")
        self.assertEqual(fb.json()["result"]["feedback_note"], "结构点评到位")

        hist = self.user_a.get("/api/critique/tasks?limit=1&offset=0")
        self.assertEqual(hist.status_code, 200)
        self.assertEqual(hist.json()["total"], 1)
        self.assertEqual(hist.json()["limit"], 1)
        self.assertEqual(hist.json()["offset"], 0)
        self.assertEqual(len(hist.json()["tasks"]), 1)

        hist_page2 = self.user_a.get("/api/critique/tasks?limit=1&offset=1")
        self.assertEqual(hist_page2.json()["total"], 1)
        self.assertEqual(len(hist_page2.json()["tasks"]), 0)

        hist_doubao = self.user_a.get("/api/critique/tasks?slots=doubao")
        self.assertEqual(hist_doubao.json()["total"], 1)
        self.assertEqual(hist_doubao.json()["filtered_slots"], ["doubao"])

        hist_gemini = self.user_a.get("/api/critique/tasks?slots=gemini")
        self.assertEqual(hist_gemini.json()["total"], 0)
        self.assertEqual(len(hist_gemini.json()["tasks"]), 0)

        hist_multi = self.user_a.get("/api/critique/tasks?slots=gemini,gpt")
        self.assertEqual(hist_multi.json()["total"], 1)

        self.assertEqual(self.user_a.get(f"/media/critique/{task_id}").status_code, 200)
        self.assertEqual(self.user_a.get(f"/media/critique/{task_id}?w=64").status_code, 200)
        self.assertEqual(self.admin_client.get(f"/media/critique/{task_id}").status_code, 200)

        self.assertEqual(self.user_b.get(f"/api/critique/tasks/{task_id}").status_code, 404)
        self.assertEqual(self.user_b.get(f"/media/critique/{task_id}").status_code, 404)
        self.assertEqual(
            self.user_b.post(
                f"/api/critique/results/{doubao_res_id}/feedback",
                json={"vote": "down", "note": "偷改"},
            ).status_code,
            404,
        )
        self.assertEqual(self.user_b.delete(f"/api/critique/tasks/{task_id}").status_code, 404)

        ov = self.admin_client.get("/api/admin/critique/overview?vote=up")
        self.assertEqual(ov.status_code, 200)
        ov_data = ov.json()
        doubao_stat = next(s for s in ov_data["stats"] if s["slot"] == "doubao")
        self.assertEqual(doubao_stat["up_count"], 1)
        self.assertEqual(len(ov_data["recent"]), 1)
        self.assertEqual(ov_data["recent"][0]["username"], "expert_a")

        self.assertEqual(self.user_a.delete(f"/api/critique/tasks/{task_id}").status_code, 200)
        self.assertEqual(len(self.user_a.get("/api/critique/tasks").json()["tasks"]), 0)

    def test_recover_interrupted_marks_running_as_failed(self) -> None:
        user = dbm.get_user_by_username("expert_a")
        task = storage.create_task(
            user_id=user["id"],
            relpath="critiques/2026-12-15/a.png",
            original_name="a.png",
            md5="deadbeef",
            slot_specs=[{"slot": "doubao", "label": "豆包", "model": "m1", "thinking_level": "low"}],
        )
        recovered = storage.recover_interrupted()
        self.assertEqual(recovered, 1)
        after = storage.get_task(task["id"])
        self.assertEqual(after["status"], "failed")
        self.assertEqual(after["results"][0]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
