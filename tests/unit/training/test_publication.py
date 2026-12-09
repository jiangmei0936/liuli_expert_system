"""Deployment-bound cumulative windows and crash-journal golden cases."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import db
from app.scoring import endpoints, settings
from app.training import deployments, publication
from contracts.scoring import Readiness


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="liuli-publication-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for target, name, value in (
            (db, "DB_PATH", self.root / "app.db"),
            (publication, "DATA_DIR", self.root),
        ):
            context = patch.object(target, name, value)
            context.start()
            self.addCleanup(context.stop)
        context = patch.object(settings, "backend_file", return_value=self.root / "backend.json")
        context.start()
        self.addCleanup(context.stop)
        self.previous = deployments.register_existing(
            model_id="old", model_version="v1", service_url="http://old:8011",
            activated_at="2000-01-01T00:00:00+00:00",
        )
        self.old_endpoint = endpoints.Endpoint("http://old:8011", "old", "v1", self.previous["id"])
        endpoints._write_active(self.old_endpoint)
        context = patch.object(endpoints, "fetch_readiness", return_value=Readiness(
            api_version="1", ready=True, model={"id": "new", "version": "v2"},
        ))
        context.start()
        self.addCleanup(context.stop)

    def activate(self, expected=None):
        return publication.activate(
            service_url="http://new:8011", model_id="new", model_version="v2", model_key=None,
            expected_deployment_id=expected or self.previous["id"], actor_id="admin", reason="test",
        )

    def test_new_window_and_inflight_old_snapshot_are_distinct(self):
        current = self.activate()
        self.assertNotEqual(current["id"], self.previous["id"])
        self.assertNotEqual(current["activated_at"], self.previous["activated_at"])
        self.assertEqual(deployments.request_context(self.old_endpoint)["id"], self.previous["id"])
        self.assertEqual(deployments.request_context(endpoints.active_endpoint())["id"], current["id"])
        repeated = self.activate(current["id"])
        self.assertEqual(repeated["id"], current["id"])
        self.assertEqual(repeated["activated_at"], current["activated_at"])
        with self.assertRaises(ValueError):
            self.activate()  # A stale browser cannot reset or replace the current window.

    def test_database_failure_restores_exact_previous_pointer(self):
        before = settings.backend_file().read_bytes()
        with patch.object(publication, "_finish", side_effect=OSError("database unavailable")):
            with self.assertRaises(OSError):
                self.activate()
        self.assertEqual(settings.backend_file().read_bytes(), before)
        self.assertEqual(deployments.active()["id"], self.previous["id"])

    def test_crash_after_pointer_write_reconciles_metadata_only(self):
        with patch.object(publication, "_finish", side_effect=SystemExit("simulated crash")):
            with self.assertRaises(SystemExit):
                self.activate()
        pointer = settings.backend_file().read_bytes()
        self.assertEqual(deployments.active()["id"], self.previous["id"])
        publication.reconcile()
        self.assertEqual(settings.backend_file().read_bytes(), pointer)
        self.assertEqual(deployments.active()["model_id"], "new")

    def test_crash_before_pointer_write_never_activates_candidate(self):
        before = settings.backend_file().read_bytes()
        with patch.object(endpoints, "_write_active", side_effect=SystemExit("simulated crash")):
            with self.assertRaises(SystemExit):
                self.activate()
        publication.reconcile()
        self.assertEqual(settings.backend_file().read_bytes(), before)
        self.assertEqual(deployments.active()["id"], self.previous["id"])
        self.assertEqual(len(deployments.history()), 1)
