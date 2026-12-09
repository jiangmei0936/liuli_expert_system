"""Synthetic end-to-end receipts; these metrics are never model quality evidence."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import torch

from contracts.training_artifacts import read_saved_report, validate_completed
from contracts.training import UNCLASSIFIED
from services.art_model.model import canonical, sha256
from services.trainer.data import read_manifest
from services.trainer.runner import run_job
from tests.fixtures.trainer import tiny_fixture


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="liuli-trainer-synthetic-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_evaluation_freezes_validation_policy_not_oracle_test_head(self):
        spec, _ = tiny_fixture(self.root)
        with patch.dict("os.environ", {"TRAINER_ALLOW_SYNTHETIC": "1"}):
            result = run_job(spec, self.root)
        registered = validate_completed(self.root, spec, result)
        report_path = self.root / result["report_relpath"]
        report = json.loads(report_path.read_text())
        self.assertEqual(report["selection"]["policy"], "expert")
        self.assertEqual(report["runtime"]["inference_precision"], "float32")
        self.assertEqual(report["validation"]["full_eight_band"]["mixed"]["total"]["correct"], 2)
        # Test labels favor yuanlun, but selecting it now would leak test truth.
        self.assertEqual(report["test"]["full_eight_band"]["mixed"]["total"]["correct"], 0)
        self.assertEqual(report["diagnostic_source_routed_test"]["full_eight_band"]["mixed"]["total"]["correct"], 2)
        self.assertTrue(registered["metadata"]["synthetic_only"])
        bundle = json.loads((self.root / result["bundle_relpath"] / "bundle.json").read_text())
        self.assertFalse(bundle["deployment_ready"])
        self.assertEqual(read_saved_report(self.root, spec, result)["test"], report["test"])
        report_path.write_text("{}")
        with self.assertRaises(ValueError):
            validate_completed(self.root, spec, result)
        with self.assertRaises(ValueError):
            read_saved_report(self.root, spec, result)

    def test_train_remainder_window_checkpoint_and_full_state_export(self):
        spec, _ = tiny_fixture(self.root, mode="train", head_policy="expert")
        with patch.dict("os.environ", {"TRAINER_ALLOW_SYNTHETIC": "1"}):
            result = run_job(spec, self.root)
        self.assertEqual(result["state"], "succeeded")
        validate_completed(self.root, spec, result)
        saved = torch.load(self.root / spec.output_relpath / "last_state.pt", map_location="cpu", weights_only=True)
        # 8 samples / batch2 ->4 microbatches; accumulation3 must retain the last2 samples.
        self.assertEqual(int(saved["optimizer"]["state"][0]["step"]), 2)
        self.assertTrue(any(key.startswith("vision_tower.") for key in saved["model"]))
        self.assertIn("python_rng", saved)
        initial = torch.load(self.root / "training/models/tiny/best.pt", map_location="cpu", weights_only=True)["model"]
        self.assertFalse(torch.equal(initial["heads.2.5.bias"], saved["model"]["heads.2.5.bias"]))
        for key, tensor in initial.items():
            if key.startswith(("vision_tower.", "heads.0.", "heads.1.")):
                self.assertTrue(torch.equal(tensor, saved["model"][key]), key)
        with self.assertRaises(ValueError):
            run_job(spec, self.root)

    def test_synthetic_requires_explicit_isolation(self):
        spec, _ = tiny_fixture(self.root)
        with patch.dict("os.environ", {"TRAINER_ALLOW_SYNTHETIC": "0"}):
            with self.assertRaises(ValueError):
                run_job(spec, self.root)
        result = json.loads((self.root / spec.output_relpath / "result.json").read_text())
        self.assertEqual(result["state"], "failed")

    def test_historical_unclassified_can_be_evaluated_but_never_trained(self):
        spec, rows = tiny_fixture(self.root)
        rows[0]["category"] = rows[10]["category"] = UNCLASSIFIED
        manifest = self.root / spec.dataset.manifest_relpath
        manifest.write_text("".join(canonical(row) + "\n" for row in rows))
        spec.dataset.manifest_sha256 = sha256(manifest)
        with self.assertRaises(ValueError):
            read_manifest(self.root, spec.dataset)
        with patch.dict("os.environ", {"TRAINER_ALLOW_SYNTHETIC": "1"}):
            result = run_job(spec, self.root)
        validate_completed(self.root, spec, result)
