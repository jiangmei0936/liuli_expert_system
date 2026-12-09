"""管理端评分服务路由：鉴权、GET 状态、PUT 切换成功/失败。"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import auth as app_auth
from app.scoring import endpoints, routes
from app.training import access as training_access
from contracts.scoring import ModelIdentity, Readiness


def _client():
    app = FastAPI()
    app.include_router(routes.router)
    admin = {"id": 1, "username": "a"}
    app.dependency_overrides[app_auth.require_admin] = lambda: admin
    app.dependency_overrides[training_access.require_single_admin] = lambda: admin
    return TestClient(app)


class ScoringServiceRouteTests(unittest.TestCase):
    def test_get_returns_endpoint_and_health(self):
        ep = endpoints.Endpoint(
            service_url="http://scorer:8011", model_id="m", model_version="v1"
        )
        with mock.patch.object(
            endpoints, "active_endpoint", return_value=ep
        ), mock.patch.object(routes, "service_health", return_value={"ok": True}):
            r = _client().get("/api/admin/scoring-service")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["endpoint"]["service_url"], "http://scorer:8011")
        self.assertNotIn("token", json.dumps(body))
        self.assertTrue(body["health"]["ok"])

    def test_get_config_error(self):
        with mock.patch.object(
            endpoints,
            "active_endpoint",
            side_effect=endpoints.EndpointConfigError("corrupt"),
        ), mock.patch.object(routes, "service_health", return_value={}):
            body = _client().get("/api/admin/scoring-service").json()
        self.assertEqual(body["config_error"], "corrupt")
        self.assertIsNone(body["endpoint"])

    def test_put_success(self):
        ep = endpoints.Endpoint(
            service_url="http://new:8011", model_id="m", model_version="v2"
        )
        ready = Readiness(
            api_version="1", ready=True,
            model=ModelIdentity(id="m", version="v2"))
        with mock.patch.object(
            endpoints, "switch", return_value=ep
        ), mock.patch.object(
            endpoints, "fetch_readiness", return_value=ready
        ), mock.patch.object(
            routes.training_deployments, "active", return_value=None
        ), mock.patch.object(routes, "service_health"):
            r = _client().put(
                "/api/admin/scoring-service",
                json={"service_url": "http://new:8011"},
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["endpoint"]["model_id"], "m")

    def test_put_managed_model_rejected(self):
        ready = Readiness(
            api_version="1", ready=True,
            model=ModelIdentity(id="model_" + "a" * 32, version="v2"))
        with mock.patch.object(
            endpoints, "fetch_readiness", return_value=ready
        ), mock.patch.object(endpoints, "switch") as switch, \
                mock.patch.object(routes, "service_health"):
            r = _client().put(
                "/api/admin/scoring-service",
                json={"service_url": "http://new:8011"},
            )
        self.assertEqual(r.status_code, 409)
        switch.assert_not_called()

    def test_put_registered_deployment_goes_publication(self):
        ready = Readiness(
            api_version="1", ready=True,
            model=ModelIdentity(id="ext-svc", version="v3"))
        with mock.patch.object(
            endpoints, "fetch_readiness", return_value=ready
        ), mock.patch.object(
            routes.training_deployments, "active",
            return_value={"id": "deployment_x"}
        ), mock.patch.object(
            routes.training_publication, "activate",
            return_value={"id": "deployment_new", "service_url": "http://new:8011",
                          "model_id": "ext-svc", "model_version": "v3"}
        ) as activate, mock.patch.object(endpoints, "switch") as switch, \
                mock.patch.object(routes, "service_health"):
            r = _client().put(
                "/api/admin/scoring-service",
                json={"service_url": "http://new:8011"},
            )
        self.assertEqual(r.status_code, 200)
        switch.assert_not_called()
        activate.assert_called_once()
        self.assertEqual(activate.call_args.kwargs["expected_deployment_id"],
                         "deployment_x")

    def test_put_probe_failure_502_keeps_active(self):
        with mock.patch.object(
            endpoints,
            "fetch_readiness",
            side_effect=endpoints.EndpointConfigError("not ready: x"),
        ), mock.patch.object(routes, "service_health"):
            r = _client().put(
                "/api/admin/scoring-service",
                json={"service_url": "http://bad:8011"},
            )
        self.assertEqual(r.status_code, 502)
        self.assertIn("not ready", r.json()["detail"])

    def test_put_invalid_url_400(self):
        with mock.patch.object(routes, "service_health"):
            r = _client().put(
                "/api/admin/scoring-service",
                json={"service_url": "ftp://x"},
            )
        self.assertEqual(r.status_code, 400)

    def test_unauthenticated_denied(self):
        app = FastAPI()
        app.include_router(routes.router)  # 不覆盖 require_admin → 真实依赖
        r = TestClient(app).get("/api/admin/scoring-service")
        self.assertIn(r.status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()
