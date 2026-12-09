"""Deletion scope and byte totals are independent of database/controller choices."""

import tempfile
import unittest
from pathlib import Path

from contracts.model_control import model_files_plan


class ModelFilesPlanTests(unittest.TestCase):
    def test_only_weight_and_restart_state_are_counted(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            key = "model_" + "a" * 32
            run = root / "training/runs" / ("train_" + "a" * 32)
            (run / "model").mkdir(parents=True)
            (run / "model/best.pt").write_bytes(b"a" * 5)
            (run / "last_state.pt").write_bytes(b"b" * 9)
            (run / "report.json").write_text('{"must": "survive"}')
            (run / "model/bundle.json").write_text('{"must": "survive"}')
            plan = model_files_plan(root, key)
            self.assertEqual(plan["logical_bytes"], 14)
            self.assertEqual(len(plan["files"]), 2)
            self.assertFalse(any(item["relpath"].endswith(".json") for item in plan["files"]))
            digest = plan["plan_sha256"]
            (run / "last_state.pt").write_bytes(b"changed")
            self.assertNotEqual(model_files_plan(root, key)["plan_sha256"], digest)
            with self.assertRaises(ValueError):
                model_files_plan(root, "baseline-siglip2")
            (run / "model/best.pt").unlink()
            (run / "model/best.pt").symlink_to(run / "report.json")
            with self.assertRaises(ValueError):
                model_files_plan(root, key)
