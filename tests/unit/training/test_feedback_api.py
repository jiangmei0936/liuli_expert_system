"""P2 管理员 API：监控/反馈/发布路由的鉴权、入参校验与错误映射。"""

from __future__ import annotations

import types
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.training
from app.training import access, dataset_routes, feedback_routes
from app.training.catalog import RevisionConflict


def _client(usernames=("admin",), admin=None):
    admin = admin or {"id": 7, "username": "admin"}
    app = FastAPI()
    app.include_router(feedback_routes.router)
    app.include_router(dataset_routes.router)
    return (
        TestClient(app, raise_server_exceptions=False),
        mock.patch.object(access, "require_admin", return_value=admin),
        mock.patch.object(access, "admin_usernames", return_value=set(usernames)),
    )


def _feedback_dto(**over):
    dto = {
        "id": "feedback_1", "seq": 3, "review_id": "sr_1", "item_id": "sc_1",
        "user_id": "usr_1", "username": "expert1", "prediction_id": "prediction_1",
        "model_id": "art-score-clip", "model_version": "v1",
        "deployment_id": "dep_1", "prediction_score": 82.5,
        "prediction_label": "80-84", "input_relpath": "scores/a.png",
        "current_relpath": "scores/a.png", "review_category": "素描头像",
        "state": None, "admin_reason": None, "sample_id": None,
        "adopted_annotation_id": None, "snapshot": {"score_verdict": "agree"},
        "proposal": {"category": "素描头像", "label": "80-84", "point_score": None,
                     "label_type": "AGREE_ONLY", "weight": 0.5},
        "created_at": "2026-11-16T00:00:00+00:00",
        "revisions": [], "adjudications": [], "is_latest": True,
    }
    dto.update(over)
    return dto


class GateTests(unittest.TestCase):
    def test_anonymous_401_on_all_new_endpoints(self):
        app = FastAPI()
        app.include_router(feedback_routes.router)
        app.include_router(dataset_routes.router)
        client = TestClient(app, raise_server_exceptions=False)
        for path in (
            "/api/admin/training/monitor",
            "/api/admin/training/deployments",
            "/api/admin/training/feedback",
            "/api/admin/training/feedback/feedback_1",
            "/api/admin/training/feedback/feedback_1/image",
            "/api/admin/training/selection/changes",
        ):
            self.assertEqual(client.get(path).status_code, 401, path)
        self.assertEqual(
            client.post("/api/admin/training/reminders/r/acknowledge").status_code, 401)
        self.assertEqual(
            client.post("/api/admin/training/feedback/f/adjudicate", json={}).status_code, 401)
        self.assertEqual(
            client.post("/api/admin/training/selection/preview", json={}).status_code, 401)
        self.assertEqual(
            client.post("/api/admin/training/datasets", json={}).status_code, 401)

    def test_multi_admin_config_403(self):
        client, patch_admin, patch_names = _client(usernames=("admin", "other"))
        with patch_admin, patch_names:
            self.assertEqual(client.get("/api/admin/training/monitor").status_code, 403)

    def test_non_whitelisted_admin_403(self):
        client, patch_admin, patch_names = _client(
            admin={"id": 9, "username": "expert"})
        with patch_admin, patch_names:
            self.assertEqual(client.get("/api/admin/training/feedback").status_code, 403)


class MonitorTests(unittest.TestCase):
    def test_monitor_and_deployments(self):
        client, patch_admin, patch_names = _client()
        snap = {"deployment": {"id": "dep_1"}, "statistics": {"status": "normal"},
                "reminders": [], "unknown_source_reviews": 0}
        with patch_admin, patch_names, \
             mock.patch.object(feedback_routes.monitor, "snapshot", return_value=snap), \
             mock.patch.object(feedback_routes.deployments, "active",
                               return_value={"id": "dep_1"}), \
             mock.patch.object(feedback_routes.deployments, "history",
                               return_value=[{"id": "dep_1"}]):
            data = client.get("/api/admin/training/monitor").json()
            self.assertEqual(data["statistics"]["status"], "normal")
            self.assertEqual(client.get("/api/admin/training/deployments").json()["active"]["id"], "dep_1")

    def test_acknowledge_missing_404(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names, \
             mock.patch.object(feedback_routes.monitor, "acknowledge",
                               side_effect=LookupError("提醒记录不存在")):
            r = client.post("/api/admin/training/reminders/rem_x/acknowledge")
        self.assertEqual(r.status_code, 404)


class FeedbackListTests(unittest.TestCase):
    def test_list_validation(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names:
            self.assertEqual(
                client.get("/api/admin/training/feedback?state=weird").status_code, 400)
            self.assertEqual(
                client.get("/api/admin/training/feedback?limit=0").status_code, 422)

    def test_list_and_detail(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names, \
             mock.patch.object(feedback_routes.feedback_store, "list_feedback",
                               return_value={"total": 1, "items": [_feedback_dto()]}), \
             mock.patch.object(feedback_routes.feedback_store, "get_feedback",
                               side_effect=lambda fid: _feedback_dto() if fid == "feedback_1" else None):
            data = client.get("/api/admin/training/feedback?state=pending").json()
            self.assertEqual(data["total"], 1)
            self.assertEqual(client.get("/api/admin/training/feedback/feedback_1").json()
                             ["feedback"]["seq"], 3)
            self.assertEqual(
                client.get("/api/admin/training/feedback/feedback_missing").status_code, 404)
            self.assertEqual(
                client.get("/api/admin/training/feedback/feedback_missing/image").status_code, 404)


class AdjudicateTests(unittest.TestCase):
    def _adjudication(self, result=None, error=None):
        fake = types.SimpleNamespace()
        if error is not None:
            fake.adjudicate = mock.Mock(side_effect=error)
        else:
            fake.adjudicate = mock.Mock(return_value=result or _feedback_dto(state="accepted"))
        return mock.patch.object(app.training, "adjudication", fake, create=True)

    def test_body_validation(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names:
            base = {"expected_seq": 3, "state": "accepted", "reason": "核实"}
            self.assertEqual(client.post("/api/admin/training/feedback/f/adjudicate",
                                         json={**base, "state": "bogus"}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/feedback/f/adjudicate",
                                         json={**base, "state": "corrected"}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/feedback/f/adjudicate",
                                         json={**base, "state": "corrected",
                                               "category": "素描头像"}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/feedback/f/adjudicate",
                                         json={**base, "reason": "  "}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/feedback/f/adjudicate",
                                         json={**base, "point_score": 101}).status_code, 400)

    def test_accepted_and_stale_409(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names, self._adjudication() as module:
            r = client.post("/api/admin/training/feedback/f/adjudicate",
                            json={"expected_seq": 3, "state": "accepted", "reason": "属实"})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(module.adjudicate.call_args.kwargs["expected_seq"], 3)
        # 更正允许明确未分类（D06：样本保留但不可训练）
        with patch_admin, patch_names, self._adjudication():
            r = client.post("/api/admin/training/feedback/f/adjudicate",
                            json={"expected_seq": 3, "state": "corrected",
                                  "category": "未分类", "label": "80-84", "reason": "无法判断"})
            self.assertEqual(r.status_code, 200)
        with patch_admin, patch_names, self._adjudication(error=RevisionConflict("已变化")):
            r = client.post("/api/admin/training/feedback/f/adjudicate",
                            json={"expected_seq": 1, "state": "accepted", "reason": "x"})
            self.assertEqual(r.status_code, 409)
        with patch_admin, patch_names, self._adjudication(error=ValueError("非法")):
            r = client.post("/api/admin/training/feedback/f/adjudicate",
                            json={"expected_seq": 1, "state": "accepted", "reason": "x"})
            self.assertEqual(r.status_code, 400)
        with patch_admin, patch_names, self._adjudication(error=LookupError("不存在")):
            r = client.post("/api/admin/training/feedback/f/adjudicate",
                            json={"expected_seq": 1, "state": "accepted", "reason": "x"})
            self.assertEqual(r.status_code, 404)


class SelectionPublishTests(unittest.TestCase):
    def _datasets(self, result=None, error=None):
        fake = types.SimpleNamespace()
        if error is not None:
            fake.preview = mock.Mock(side_effect=error)
            fake.publish = mock.Mock(side_effect=error)
        else:
            fake.preview = mock.Mock(
                return_value={"sample_ids": ["s1"], "annotation_ids": ["a1"], "summary": {}})
            fake.publish = mock.Mock(return_value={"id": "B1", "name": "v1"})
        return mock.patch.object(app.training, "datasets", fake, create=True)

    def test_preview_exclusive_and_whitelist(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names:
            # XOR 用 is-not-None：空 filters 与 ids 同时给也拒绝
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"category": "素描头像"}, "sample_ids": ["s1"]})
            self.assertEqual(r.status_code, 400)
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {}, "sample_ids": ["s1"]})
            self.assertEqual(r.status_code, 400)
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"evil": "drop table"}})
            self.assertEqual(r.status_code, 400)
            # 空样本列表：pydantic min_length=1，不得落到“预览全部”
            r = client.post("/api/admin/training/selection/preview",
                            json={"sample_ids": []})
            self.assertEqual(r.status_code, 422)

    def test_preview_strict_filters(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names:
            for body in (
                {"filters": {"eligible": "1"}},
                {"filters": {"eligible": "yes"}},
                {"filters": {"eligible": 0}},
                {"filters": {"eligible": None, "category": {"x": 1}}},
                {"filters": {"q": ["a", "b"]}},
                {"filters": {"category": "不存在的画种"}},
                {"filters": {"label": "99-100"}},
                {"filters": {"source_group": "evil"}},
                {"filters": {"split": "holdout"}},
                {"filters": {"quality_status": "weird"}},
                {"filters": {"origin": "weird"}},
                {"filters": {"q": "x" * 201}},
            ):
                r = client.post("/api/admin/training/selection/preview", json=body)
                self.assertEqual(r.status_code, 400, body)

    def test_preview_eligible_normalized_and_q_trimmed(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names, self._datasets() as module:
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"eligible": "false"}})
            self.assertEqual(r.status_code, 200)
            self.assertIs(module.preview.call_args.kwargs["filters"]["eligible"], False)
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"eligible": True, "q": "  素描  "}})
            self.assertEqual(r.status_code, 200)
            filters = module.preview.call_args.kwargs["filters"]
            self.assertIs(filters["eligible"], True)
            self.assertEqual(filters["q"], "素描")
            # 未分类是合法类别值；未分类样本仍可被预览（冻结由核心拒绝）
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"category": "未分类",
                                              "quality_status": "unclassified"}})
            self.assertEqual(r.status_code, 200)
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"origin": "feedback"}})
            self.assertEqual(r.status_code, 200)
            self.assertEqual(module.preview.call_args.kwargs["filters"]["origin"], "feedback")

    def test_preview_and_publish_ok(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names, self._datasets() as module:
            r = client.post("/api/admin/training/selection/preview",
                            json={"filters": {"category": "素描头像"}})
            self.assertEqual(r.status_code, 200)
            r = client.post("/api/admin/training/datasets", json={
                "name": "v1", "sample_ids": ["s1", "s2"], "mode": "preserve",
                "ratios": {"train": 0.8, "val": 0.1, "test": 0.1},
                "seed": 42, "protect_b0_test": True, "parent_id": "B0",
            })
            self.assertEqual(r.status_code, 200)
            kwargs = module.publish.call_args
            self.assertEqual(kwargs.args[0], "v1")
            self.assertEqual(kwargs.kwargs["ratios"], (0.8, 0.1, 0.1))
            self.assertTrue(kwargs.kwargs["protect_b0_test"])

    def test_publish_validation_and_400(self):
        client, patch_admin, patch_names = _client()
        with patch_admin, patch_names:
            base = {"name": "v1", "sample_ids": ["s1"], "mode": "preserve"}
            self.assertEqual(client.post("/api/admin/training/datasets",
                                         json={**base, "mode": "random"}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/datasets",
                                         json={**base, "overrides": {"s1": "holdout"}}).status_code, 400)
            self.assertEqual(client.post("/api/admin/training/datasets",
                                         json={**base, "name": "x" * 101}).status_code, 422)
            self.assertEqual(client.post("/api/admin/training/datasets",
                                         json={**base, "sample_ids": []}).status_code, 422)
        with patch_admin, patch_names, self._datasets(error=ValueError("不可训练样本")):
            r = client.post("/api/admin/training/datasets", json=base)
            self.assertEqual(r.status_code, 400)
        with patch_admin, patch_names, self._datasets(error=RevisionConflict("已变化")):
            r = client.post("/api/admin/training/datasets", json=base)
            self.assertEqual(r.status_code, 409)

    def test_changes_route(self):
        client, patch_admin, patch_names = _client()
        fake = types.SimpleNamespace()
        fake.changes = mock.Mock(return_value={
            "reference": {"id": "B0", "name": "基线", "created_at": "2026-11-16"},
            "online_reference_id": None,
            "notice": "在线外部模型未登记训练数据版本；默认参照 B0，不推断其训练血缘。",
            "counts": {"new_images": 1, "unseen_eligible_annotations": 2,
                       "changed_existing_images": 0, "pending_feedback": 3,
                       "disputed_feedback": 1, "new_feedback_revisions": 4},
            "new_eligible_sample_ids": ["s1", "s2"],
        })
        with patch_admin, patch_names, \
             mock.patch.object(app.training, "datasets", fake, create=True):
            data = client.get("/api/admin/training/selection/changes").json()
            self.assertEqual(data["reference"]["id"], "B0")
            self.assertEqual(data["counts"]["pending_feedback"], 3)
            self.assertEqual(data["new_eligible_sample_ids"], ["s1", "s2"])
            self.assertEqual(fake.changes.call_args.args, (None,))
            client.get("/api/admin/training/selection/changes?reference_id=B0")
            self.assertEqual(fake.changes.call_args.args, ("B0",))
        fake.changes = mock.Mock(side_effect=LookupError("参照数据版本不存在"))
        with patch_admin, patch_names, \
             mock.patch.object(app.training, "datasets", fake, create=True):
            self.assertEqual(
                client.get("/api/admin/training/selection/changes").status_code, 404)


if __name__ == "__main__":
    unittest.main()
