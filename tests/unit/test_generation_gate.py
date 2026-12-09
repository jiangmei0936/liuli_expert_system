"""内置生图执行退役：上传入口已删除（404），启动不再恢复/派发任何生图任务。

经 tests/run.py 在 source-only 沙箱副本里运行；直接执行也会在
导入 app.main 之前被 tests.unit 的包守卫拦在真实检出之外。
"""

from __future__ import annotations

import io
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

# 必须先于任何 app.* 导入：tests.unit 包守卫校验沙箱标记且拒绝 .env，
# 否则 `python tests/unit/test_generation_gate.py` 也能绕开发现机制碰到真实库
from tests.unit import _ROOT as TEST_ROOT  # noqa: E402

if "pillow_heif" not in sys.modules:
    _heif = types.ModuleType("pillow_heif")
    _heif.register_heif_opener = lambda *a, **kw: None
    sys.modules["pillow_heif"] = _heif

import app.config as app_config  # noqa: E402
import app.db as app_db  # noqa: E402
import app.main as main  # noqa: E402  需在沙箱确认后导入


def _png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 64)).save(buf, format="PNG")
    return buf.getvalue()


def _client():
    from fastapi.testclient import TestClient

    return TestClient(main.app)


class SandboxIsolationTests(unittest.TestCase):
    """整个模块只在一次性源码副本里跑：路径必须落在沙箱根下。"""

    def test_app_paths_rooted_in_sandbox(self):
        self.assertEqual(Path(app_config.ROOT).resolve(), TEST_ROOT)
        self.assertEqual(Path(main.DATA_DIR).resolve(), TEST_ROOT / "data")
        self.assertEqual(
            Path(app_db.DB_PATH).resolve(), TEST_ROOT / "data" / "app.db"
        )
        self.assertFalse((TEST_ROOT / ".env").exists())
        self.assertFalse((TEST_ROOT / "runtime").exists())


class StartupRetirementTests(unittest.TestCase):
    def _run_startup(self, env_value):
        with mock.patch.dict(
            os.environ, {"GENERATION_ENABLED": env_value}
        ), mock.patch.object(main, "bootstrap_admins") as admins, \
            mock.patch.object(
                main, "reset_interrupted_scoring", return_value=0
            ) as score_reset, mock.patch.object(
                threading, "Thread"
            ) as thread_cls, mock.patch.object(
                main, "start_scoring_workers"
            ) as workers:
            main.on_startup()
        return admins, score_reset, thread_cls, workers

    def test_startup_only_scoring_hooks(self):
        admins, score_reset, thread_cls, workers = self._run_startup("")
        admins.assert_called_once()
        score_reset.assert_called_once()
        workers.assert_called_once()
        # 内置生图已移除：启动不得派发任何线程（含旧 seed 出图循环）
        thread_cls.assert_not_called()

    def test_stale_flag_does_not_restore_generation(self):
        # GENERATION_ENABLED=1 是遗留死开关：不得恢复任务、不得起出图线程
        admins, score_reset, thread_cls, workers = self._run_startup("1")
        admins.assert_called_once()
        score_reset.assert_called_once()
        workers.assert_called_once()
        thread_cls.assert_not_called()


class PresetsRetirementTests(unittest.TestCase):
    def _auth(self):
        # require_any 定义在 main 内，override 键是 main.require_any
        main.app.dependency_overrides[main.require_any] = lambda: {
            "id": 1
        }
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_presets_empty_generation_even_with_stale_flag(self):
        self._auth()
        sys.modules.pop("art.generator", None)
        with mock.patch.dict(os.environ, {"GENERATION_ENABLED": "1"}):
            r = _client().get("/api/presets")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["generate"], {})
        self.assertEqual(body["repaint"], {})
        self.assertEqual(len(body["review_categories"]), 7)
        self.assertNotIn("art.generator", sys.modules)


class ScoreUploadCategoryTests(unittest.TestCase):
    def _admin(self):
        from app import auth as app_auth

        main.app.dependency_overrides[app_auth.require_admin] = lambda: {
            "id": 1,
            "username": "a",
        }
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_score_upload_requires_category(self):
        self._admin()
        r = _client().post(
            "/api/admin/library/score",
            files={"files": ("a.png", _png_bytes(), "image/png")},
            data={},
        )
        self.assertIn(r.status_code, (400, 422))

    def test_score_upload_rejects_invalid_category(self):
        self._admin()
        r = _client().post(
            "/api/admin/library/score",
            files={"files": ("a.png", _png_bytes(), "image/png")},
            data={"review_category": "照片"},
        )
        self.assertEqual(r.status_code, 400)
        self.assertIn("素描头像", r.json()["detail"])

    def test_score_upload_writes_category_atomically(self):
        self._admin()
        r = _client().post(
            "/api/admin/library/score",
            files={"files": ("gate-cat.png", _png_bytes(), "image/png")},
            data={"review_category": "色彩风景"},
        )
        self.assertEqual(r.status_code, 200, r.text)
        accepted = r.json()["accepted"]
        self.assertEqual(len(accepted), 1)
        item = main.get_score_item(accepted[0]["id"])
        self.assertEqual(item["art_type_cn"], "色彩风景")


class RetiredGenerationUploadTests(unittest.TestCase):
    """生图上传路由已删除：已认证/未认证请求一律 404，不建任务、不落盘。"""

    def _admin(self):
        from app import auth as app_auth

        main.app.dependency_overrides[app_auth.require_admin] = lambda: {
            "id": 1,
            "username": "a",
        }
        self.addCleanup(main.app.dependency_overrides.clear)

    def test_admin_generate_upload_route_gone_404_no_writes(self):
        self._admin()
        with mock.patch.object(
            app_db, "create_item", side_effect=AssertionError("gen create")
        ), mock.patch.dict(os.environ, {"GENERATION_ENABLED": "1"}):
            r = _client().post(
                "/api/admin/library/generate",
                files={"files": ("a.png", _png_bytes(), "image/png")},
                data={"category": "素描", "subcategory": "头像"},
            )
        self.assertEqual(r.status_code, 404)
        work = Path(main.DATA_DIR) / "work"
        leftovers = [p for p in work.iterdir()] if work.is_dir() else []
        self.assertEqual(leftovers, [])

    def test_user_upload_route_gone_404(self):
        with mock.patch.object(
            app_db, "create_item", side_effect=AssertionError("gen create")
        ), mock.patch.dict(os.environ, {"GENERATION_ENABLED": "1"}):
            r = _client().post(
                "/api/upload",
                files={"file": ("a.png", _png_bytes(), "image/png")},
                data={
                    "kind": "generate",
                    "category": "素描",
                    "subcategory": "头像",
                },
            )
        self.assertEqual(r.status_code, 404)

    def test_unauth_upload_route_gone_404(self):
        r = _client().post("/api/upload")
        self.assertEqual(r.status_code, 404)


class HistoricalDataTests(unittest.TestCase):
    """生图执行退役不影响历史数据：已入库条目与媒体仍可查看。"""

    def _make_ready_item(self):
        media_dir = Path(main.DATA_DIR) / "originals" / "素描" / "头像"
        media_dir.mkdir(parents=True, exist_ok=True)
        media_dir.joinpath("hist.png").write_bytes(_png_bytes())
        item = app_db.create_item(
            source="seed",
            kind="generate",
            uploader_user_id=None,
            original_relpath="originals/素描/头像/hist.png",
            original_name="hist.png",
            category="sketch",
            subcategory="portrait",
            custom_prompt="",
            status="ready",
            batch_date="2026-01-01",
        )
        self.addCleanup(app_db.delete_item, item["id"])
        return item

    def test_historical_item_detail_and_media_readable(self):
        item = self._make_ready_item()
        with mock.patch.object(
            main, "require_user", return_value={"id": "u1"}
        ), mock.patch.object(
            main, "require_any", return_value={"id": "u1"}
        ), mock.patch.object(
            main, "evaluations_by_user", return_value={}
        ):
            client = _client()
            detail = client.get(f"/api/items/{item['id']}")
            self.assertEqual(detail.status_code, 200, detail.text)
            self.assertEqual(detail.json()["item"]["status"], "ready")
            media = client.get(f"/media/original/{item['id']}")
            self.assertEqual(media.status_code, 200, media.text)
            self.assertTrue(len(media.content) > 0)

if __name__ == "__main__":
    unittest.main()
