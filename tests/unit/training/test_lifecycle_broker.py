"""Broker regression tests: durable intent, frozen identity and shared-lock RPC."""

from __future__ import annotations

import asyncio
import copy
import fcntl
import os
import threading
import unittest
from unittest import mock

import httpx
from fastapi import FastAPI

from app import db
from app.training import controller_client, lifecycle, lifecycle_routes, publication
from app.training.access import require_single_admin
from tests.unit.training.test_lifecycle import (
    CANDIDATE_ID, DEPLOYMENT_ID, MODEL_ID, VERSION, _Fixture, _remote,
)


class BrokerCase(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture(self)

    def assert_mutation_unlocked(self):
        path = self.fx.root / "training/control/lifecycle.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)
        with db.db_session() as connection:
            connection.execute("BEGIN IMMEDIATE")

    def test_delete_releases_file_and_database_lock_before_mutation_rpc(self):
        def execute(model_id, confirm, checksum):
            self.assert_mutation_unlocked()
            self.assertEqual(self.fx.model_state()["state"], "deleting")
            return {"model_id": model_id, "plan_sha256": checksum, "state": "deleted"}

        with mock.patch.object(controller_client, "delete", side_effect=execute) as rpc:
            receipt = lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
            replay = lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        self.assertEqual(receipt, replay)
        self.assertEqual(rpc.call_count, 1)

    def test_unknown_delete_reuses_original_plan_even_if_remote_files_are_gone(self):
        with mock.patch.object(controller_client, "delete",
                               side_effect=controller_client.ControllerUnreachable("timeout")):
            with self.assertRaises(ValueError):
                lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        self.assertEqual(self.fx.model_state()["state"], "deleting")
        changed = {"model_id": MODEL_ID, "plan_sha256": "1" * 64, "files": []}
        with mock.patch.object(controller_client, "delete_plan", return_value=changed) as query:
            plan = lifecycle.delete_plan_for(MODEL_ID)
            self.assertEqual(plan["plan_sha256"], "0" * 64)
            with mock.patch.object(controller_client, "delete", return_value={
                    "model_id": MODEL_ID, "plan_sha256": "0" * 64, "state": "deleted"}):
                lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        query.assert_not_called()
        self.assertEqual(self.fx.model_state()["state"], "deleted")

    def test_wrong_receipt_never_marks_deleted(self):
        with mock.patch.object(controller_client, "delete", return_value={
                "model_id": "model_" + "9" * 32,
                "plan_sha256": "0" * 64, "state": "deleted"}):
            with self.assertRaisesRegex(ValueError, "回执不符"):
                lifecycle.delete_model(MODEL_ID, MODEL_ID, "0" * 64, "admin")
        self.assertEqual(self.fx.model_state()["state"], "deletion_failed")
        self.assertIsNone(self.fx.model_state()["deleted_at"])

    def test_stop_rpc_is_unlocked_and_late_ready_cannot_erase_stop(self):
        self.fx.seed_candidate()

        def stop(candidate_id, spec=None):
            self.assert_mutation_unlocked()
            self.assertEqual(lifecycle.get_candidate(candidate_id)["state"], "stopping")
            raise controller_client.ControllerUnreachable("timeout")

        with mock.patch.object(controller_client, "stop", side_effect=stop):
            row = lifecycle.stop_candidate(CANDIDATE_ID, "admin")
        self.assertEqual(row["state"], "stopping")
        row = lifecycle._merge_observation(CANDIDATE_ID, _remote())
        self.assertEqual(row["state"], "stopping")
        with mock.patch.object(controller_client, "stop",
                               return_value=_remote("stopped")):
            row = lifecycle.sync_candidate(CANDIDATE_ID)
        self.assertEqual(row["state"], "stopped")
        row = lifecycle._merge_observation(CANDIDATE_ID, _remote())
        self.assertEqual(row["state"], "stopped")

    def test_terminal_local_state_wins_over_late_prepare(self):
        def late(spec):
            with db.db_session() as connection:
                connection.execute("UPDATE training_candidates SET state='stopped'")
            return _remote("ready", spec)

        with mock.patch.object(controller_client, "prepare", side_effect=late):
            row = lifecycle.prepare(MODEL_ID, "admin")
        self.assertEqual(row["state"], "stopped")

    def test_publish_requires_fresh_full_receipt_not_cached_ready(self):
        self.fx.seed_candidate()
        self.fx.seed_trial()
        for field in ("candidate_id", "spec", "model_id", "model_version", "service_url"):
            remote = _remote()
            remote.pop(field)
            with self.subTest(field=field), \
                    mock.patch.object(controller_client, "candidate", return_value=remote), \
                    mock.patch.object(publication, "activate") as activate:
                with self.assertRaises(controller_client.ControllerUnreachable):
                    lifecycle.publish(CANDIDATE_ID, MODEL_ID, DEPLOYMENT_ID, "admin")
                activate.assert_not_called()

    def test_synthetic_ui_capability_requires_marker_and_controller_flag(self):
        with db.db_session() as connection:
            connection.execute(
                "UPDATE training_models SET metadata_json=? WHERE id=?",
                ('{"inference_version":"' + VERSION + '","synthetic_only":true}', MODEL_ID))
        self.fx.seed_candidate()
        self.fx.seed_trial()
        (self.fx.root / ".liuli-synthetic-only").write_text("isolated QA\n")
        self.fx.ready["synthetic_prepare_allowed"] = False
        self.assertFalse(lifecycle.overview()["controller"]["synthetic_prepare_allowed"])
        self.fx.ready["synthetic_prepare_allowed"] = True
        overview = lifecycle.overview()
        self.assertTrue(overview["controller"]["synthetic_prepare_allowed"])
        self.assertTrue(overview["candidates"][0]["synthetic_only"])
        self.assertFalse(overview["candidates"][0]["can_publish"])


class ControllerClientCase(unittest.TestCase):
    def response(self, status, payload):
        response = mock.Mock(status_code=status)
        response.json.return_value = payload
        return response

    def test_server_errors_and_redirects_are_unknown_not_rejected(self):
        for status in (301, 307, 500, 503):
            with self.subTest(status=status), \
                    mock.patch.object(controller_client, "_token", return_value="private-token"), \
                    mock.patch.object(controller_client, "_base", return_value="http://controller"), \
                    mock.patch.object(controller_client.requests, "request",
                                      return_value=self.response(status, {"ok": True})):
                try:
                    controller_client._request("POST", "/v1/candidates", {})
                except controller_client.ControllerUnreachable as exc:
                    self.assertNotIsInstance(exc, controller_client.ControllerRejected)
                else:
                    self.fail("Unknown submission was accepted")

    def test_deterministic_rejection_redacts_token_and_url(self):
        with mock.patch.object(controller_client, "_token", return_value="private-token"), \
                mock.patch.object(controller_client, "_base", return_value="http://controller"), \
                mock.patch.object(controller_client.requests, "request", return_value=self.response(
                    409, {"detail": "private-token https://private.invalid/secret?q=value"})):
            with self.assertRaises(controller_client.ControllerRejected) as caught:
                controller_client._request("POST", "/v1/candidates", {})
        self.assertNotIn("private-token", str(caught.exception))
        self.assertNotIn("private.invalid", str(caught.exception))

    def test_prepare_404_is_rejected_but_candidate_lookup_404_is_unknown(self):
        with mock.patch.object(controller_client, "_token", return_value="private-token"), \
                mock.patch.object(controller_client, "_base", return_value="http://controller"), \
                mock.patch.object(controller_client.requests, "request",
                                  return_value=self.response(404, {})):
            with self.assertRaises(controller_client.ControllerRejected):
                controller_client._request("POST", "/v1/candidates", {})
            with self.assertRaises(LookupError):
                controller_client._request("GET", "/v1/candidates/x", None)

    def test_candidate_receipt_is_frozen_and_rejects_credential_urls(self):
        original = _remote()
        for patch in (
                {"candidate_id": "candidate_" + "1" * 32},
                {"model_id": "model_" + "1" * 32},
                {"model_version": "sha256:" + "1" * 64},
                {"service_url": "http://name:secret@host"},
                {"service_url": "http://host?secret=value"},
                {"service_url": None},
                {"state": []}):
            with self.subTest(patch=patch), self.assertRaises(
                    controller_client.ControllerUnreachable):
                controller_client.check_candidate({**copy.deepcopy(original), **patch},
                                                   original["spec"])


class TrialThreadpoolCase(unittest.IsolatedAsyncioTestCase):
    async def test_slow_trial_does_not_block_asgi_loop(self):
        app = FastAPI()
        app.include_router(lifecycle_routes.router)
        app.dependency_overrides[require_single_admin] = lambda: {"id": "qa-admin"}

        @app.get("/probe")
        async def probe():
            return {"ok": True}

        entered, release = threading.Event(), threading.Event()

        def slow_trial(*args):
            entered.set()
            release.wait(3)
            return {"id": "trial-test"}

        transport = httpx.ASGITransport(app=app)
        with mock.patch.object(lifecycle, "trial", side_effect=slow_trial):
            async with httpx.AsyncClient(transport=transport, base_url="http://qa") as client:
                task = asyncio.create_task(client.post(
                    "/api/admin/training/candidates/" + CANDIDATE_ID + "/trial",
                    files={"file": ("qa.png", b"test")}))
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    self.assertFalse(task.done())
                    response = await asyncio.wait_for(client.get("/probe"), 1)
                    self.assertEqual(response.status_code, 200)
                finally:
                    release.set()
                    await task
