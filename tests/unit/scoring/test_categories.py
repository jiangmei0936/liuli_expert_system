"""画种类别：validate_category + 管理端指派路由 + 受保护 DB helper。

路由测试 stub DB 边界；helper 测试用临时 sqlite 库验证守卫语义，
不碰生产库。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth as app_auth
from app import db as app_db
from app.config import REVIEW_CATEGORIES
from app.scoring import categories
from app.scoring.categories import validate_category


def _client():
    app = FastAPI()
    app.include_router(categories.router)
    app.dependency_overrides[app_auth.require_admin] = lambda: {
        "id": 1,
        "username": "a",
    }
    return TestClient(app)


class ValidateCategoryTests(unittest.TestCase):
    def test_all_seven_valid(self):
        for label in REVIEW_CATEGORIES:
            self.assertEqual(validate_category(label), label)

    def test_strips_whitespace(self):
        self.assertEqual(validate_category("  素描头像  "), "素描头像")

    def test_rejects_unknown_and_empty(self):
        for bad in ("照片", "", None, "素描"):
            self.assertIsNone(validate_category(bad))


class SetCategoryHelperTests(unittest.TestCase):
    """真实 sqlite 验证守卫 UPDATE：一条语句同时守住存在性与 scoring 态。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = Path(self.tmp.name) / "app.db"
        patcher = mock.patch.object(app_db, "DB_PATH", self.db_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        app_db.init_db()

    def _insert(self, item_id, status, category=""):
        with app_db.db_session() as conn:
            conn.execute(
                "INSERT INTO score_items (id, batch_date, relpath, "
                "original_name, status, art_type_cn, created_at, updated_at) "
                "VALUES (?, '2026-01-01', 'x.png', 'x.png', ?, ?, 't', 't')",
                (item_id, status, category),
            )

    def test_failed_and_pending_accept_category(self):
        for status in ("failed", "pending", "gated", "ready"):
            with self.subTest(status=status):
                self._insert(f"item-{status}", status)
                self.assertTrue(
                    app_db.set_score_item_category(
                        f"item-{status}", "素描头像"
                    )
                )
                item = app_db.get_score_item(f"item-{status}")
                self.assertEqual(item["art_type_cn"], "素描头像")

    def test_scoring_rejects_without_write(self):
        self._insert("inflight", "scoring", "色彩静物")
        self.assertFalse(
            app_db.set_score_item_category("inflight", "素描头像")
        )
        item = app_db.get_score_item("inflight")
        self.assertEqual(item["art_type_cn"], "色彩静物")

    def test_missing_item_returns_false(self):
        self.assertFalse(app_db.set_score_item_category("nope", "素描头像"))


class CategoryRouteTests(unittest.TestCase):
    def _patch_db(self, helper_result, item):
        helper_patch = mock.patch.object(
            categories,
            "set_score_item_category",
            return_value=helper_result,
        )
        item_patch = mock.patch.object(
            categories, "get_score_item", return_value=item
        )
        calls = []
        helper_patch.start().side_effect = (
            lambda item_id, category: calls.append((item_id, category))
            or helper_result
        )
        item_patch.start()
        self.addCleanup(helper_patch.stop)
        self.addCleanup(item_patch.stop)
        return calls

    def test_assigns_category(self):
        calls = self._patch_db(True, {"id": "sc1", "status": "failed"})
        r = _client().put(
            "/api/admin/score-items/sc1/category",
            json={"review_category": "色彩静物"},
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["review_category"], "色彩静物")
        self.assertEqual(calls, [("sc1", "色彩静物")])

    def test_pending_item_assignable(self):
        self._patch_db(True, {"id": "sc2", "status": "pending"})
        r = _client().put(
            "/api/admin/score-items/sc2/category",
            json={"review_category": "单人速写"},
        )
        self.assertEqual(r.status_code, 200)

    def test_invalid_category_400_lists_valid(self):
        calls = self._patch_db(True, {"id": "sc1", "status": "failed"})
        r = _client().put(
            "/api/admin/score-items/sc1/category",
            json={"review_category": "照片"},
        )
        self.assertEqual(r.status_code, 400)
        for label in REVIEW_CATEGORIES:
            self.assertIn(label, r.json()["detail"])
        self.assertEqual(calls, [])  # 校验失败不落库

    def test_missing_item_404(self):
        self._patch_db(False, None)
        r = _client().put(
            "/api/admin/score-items/nope/category",
            json={"review_category": "素描头像"},
        )
        self.assertEqual(r.status_code, 404)

    def test_scoring_in_flight_409(self):
        # 守卫 UPDATE 未写入且行确在 scoring：409，无二次写入尝试
        self._patch_db(False, {"id": "sc1", "status": "scoring"})
        r = _client().put(
            "/api/admin/score-items/sc1/category",
            json={"review_category": "素描头像"},
        )
        self.assertEqual(r.status_code, 409)

    def test_unauthenticated_denied(self):
        app = FastAPI()
        app.include_router(categories.router)  # 不覆盖 require_admin
        r = TestClient(app).put(
            "/api/admin/score-items/sc1/category",
            json={"review_category": "素描头像"},
        )
        self.assertIn(r.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
