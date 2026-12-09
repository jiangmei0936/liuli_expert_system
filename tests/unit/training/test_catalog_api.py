"""训练数据中心 API：唯一管理员鉴权、校验与错误映射、catalog 调用边界。"""

from __future__ import annotations

import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.training import access, routes


def _authed_client(admin=None, usernames=("admin",)):
    admin = admin or {"id": 7, "username": "admin"}
    app = FastAPI()
    app.include_router(routes.router)
    return (
        TestClient(app),
        mock.patch.object(access, "require_admin", return_value=admin),
        mock.patch.object(access, "admin_usernames", return_value=set(usernames)),
    )


def _dto(**over):
    dto = {
        "id": "smp_a", "asset_sha256": "ab" * 32, "source_group": "yuanlun",
        "origin": "src", "initial_split": "train", "annotation_id": "ann_1",
        "revision": 1, "category": "素描头像", "category_raw": "素描头像",
        "label": "70-74", "label_id": 4, "point_score": None, "weight": 1.0,
        "label_type": "BAND", "quality_status": "valid", "approval_status": "baseline",
        "reason": "原始基线标签", "created_at": "2026-11-16T00:00:00+00:00",
        "original_name": "x.jpg", "eligible": True,
        "raw": {"score": "70-74"}, "history": [], "versions": [],
    }
    dto.update(over)
    return dto


class AuthTests(unittest.TestCase):
    def test_anonymous_401(self):
        app = FastAPI()
        app.include_router(routes.router)
        # 不注入身份：真实 require_admin 在无会话时抛 401
        with TestClient(app, raise_server_exceptions=False) as client:
            for path in (
                "/api/admin/training/overview",
                "/api/admin/training/samples",
                "/api/admin/training/datasets",
                "/api/admin/training/models",
                "/api/admin/training/samples/smp_a/image",
            ):
                self.assertEqual(client.get(path).status_code, 401, path)

    def test_non_whitelisted_admin_403(self):
        client, patch_admin, patch_names = _authed_client(
            admin={"id": 9, "username": "expert"}
        )
        with patch_admin, patch_names:
            response = client.get("/api/admin/training/overview")
        self.assertEqual(response.status_code, 403)

    def test_multiple_admins_configured_403(self):
        client, patch_admin, patch_names = _authed_client(usernames=("admin", "second"))
        with patch_admin, patch_names:
            response = client.get("/api/admin/training/overview")
        self.assertEqual(response.status_code, 403)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.client, patch_admin, patch_names = _authed_client()
        patch_admin.start()
        patch_names.start()
        self.addCleanup(patch_admin.stop)
        self.addCleanup(patch_names.stop)

    def test_overview_wraps_catalog(self):
        summary = {"total": 3, "unique_images": 3, "eligible": 2, "category": {}, "label": {},
                   "source_group": {}, "split": {}, "quality_status": {}, "category_bands": {}}
        with mock.patch.object(routes.catalog, "summary", return_value=summary), \
             mock.patch.object(routes.catalog, "list_models", return_value=[]), \
             mock.patch.object(routes.catalog, "list_datasets", return_value=[]):
            response = self.client.get("/api/admin/training/overview")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["summary"]["eligible"], 2)
        self.assertIn("bands", body["metadata"])
        self.assertIn("categories", body["metadata"])

    def test_samples_validation_and_passthrough(self):
        seen = {}

        def fake_list(filters, offset=0, limit=40):
            seen.update(filters)
            return {"total": 1, "items": [_dto()]}

        with mock.patch.object(routes.catalog, "list_samples", side_effect=fake_list):
            ok = self.client.get(
                "/api/admin/training/samples?category=素描头像&label=70-74"
                "&source_group=yuanlun&split=train&eligible=true&q=abc&offset=0&limit=40"
            )
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["total"], 1)
            self.assertEqual(seen["category"], "素描头像")
            self.assertTrue(seen["eligible"])
            bad = self.client.get("/api/admin/training/samples?category=不存在类别")
            self.assertEqual(bad.status_code, 400)
            bad = self.client.get("/api/admin/training/samples?label=55-59")
            self.assertEqual(bad.status_code, 400)
            bad = self.client.get("/api/admin/training/samples?limit=0")
            self.assertEqual(bad.status_code, 422)
            bad = self.client.get("/api/admin/training/samples?limit=101")
            self.assertEqual(bad.status_code, 422)

    def test_sample_detail_404(self):
        with mock.patch.object(routes.catalog, "get_sample", return_value=None):
            self.assertEqual(
                self.client.get("/api/admin/training/samples/nope").status_code, 404
            )

    def test_sample_detail_dto(self):
        with mock.patch.object(routes.catalog, "get_sample", return_value=_dto()):
            body = self.client.get("/api/admin/training/samples/smp_a").json()
        self.assertTrue(body["ok"])
        self.assertEqual(body["sample"]["category"], "素描头像")

    def test_revise_conflict_409(self):
        with mock.patch.object(
            routes.catalog, "revise_sample",
            side_effect=routes.RevisionConflict("标注已被修改，请刷新后重试"),
        ):
            response = self.client.put(
                "/api/admin/training/samples/smp_a/annotation",
                json={
                    "expected_annotation_id": "ann_1", "category": "素描头像",
                    "label": "70-74", "quality_status": "valid", "reason": "纠正",
                },
            )
        self.assertEqual(response.status_code, 409)

    def test_revise_missing_404_and_bad_value_400(self):
        with mock.patch.object(
            routes.catalog, "revise_sample", side_effect=LookupError("样本不存在")
        ):
            response = self.client.put(
                "/api/admin/training/samples/nope/annotation",
                json={
                    "expected_annotation_id": "ann_1", "category": "素描头像",
                    "label": "70-74", "quality_status": "valid", "reason": "纠正",
                },
            )
        self.assertEqual(response.status_code, 404)
        # 点分不在所选档：catalog 的 target_fields 抛 ValueError
        with mock.patch.object(
            routes.catalog, "revise_sample", side_effect=ValueError("真实点分必须落在所选八档内")
        ):
            response = self.client.put(
                "/api/admin/training/samples/smp_a/annotation",
                json={
                    "expected_annotation_id": "ann_1", "category": "素描头像",
                    "label": "70-74", "point_score": 95, "quality_status": "valid",
                    "reason": "纠正",
                },
            )
        self.assertEqual(response.status_code, 400)
        # 空原因在路由层直接 400
        response = self.client.put(
            "/api/admin/training/samples/smp_a/annotation",
            json={
                "expected_annotation_id": "ann_1", "category": "素描头像",
                "label": "70-74", "quality_status": "valid", "reason": "   ",
            },
        )
        self.assertEqual(response.status_code, 400)

    def test_image_missing_asset_404(self):
        with mock.patch.object(routes.catalog, "get_asset", return_value=None):
            self.assertEqual(
                self.client.get("/api/admin/training/samples/smp_a/image").status_code, 404
            )

    def test_image_path_confinement(self):
        with mock.patch.object(
            routes.catalog, "get_asset",
            return_value={
                "sha256": "ab" * 32, "relpath": "../../../app/main.py",
                "byte_size": 1, "width": 1, "height": 1, "media_type": "text/x-python",
            },
        ):
            response = self.client.get("/api/admin/training/samples/smp_a/image")
        self.assertIn(response.status_code, (400, 404))

    def test_datasets_and_models_lists(self):
        with mock.patch.object(routes.catalog, "list_datasets", return_value=[{"id": "B0"}]), \
             mock.patch.object(routes.catalog, "get_dataset", return_value={"id": "B0", "members": []}), \
             mock.patch.object(routes.catalog, "list_models", return_value=[{"id": "m1"}]):
            self.assertEqual(self.client.get("/api/admin/training/datasets").status_code, 200)
            self.assertEqual(self.client.get("/api/admin/training/datasets/B0").status_code, 200)
            self.assertEqual(self.client.get("/api/admin/training/models").status_code, 200)
        with mock.patch.object(routes.catalog, "get_dataset", return_value=None):
            self.assertEqual(self.client.get("/api/admin/training/datasets/none").status_code, 404)


if __name__ == "__main__":
    unittest.main()
