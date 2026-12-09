"""Explicit host CUDA check; not collected by the normal CPU-only discovery."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import torch

from contracts.training_artifacts import validate_completed
from services.scorer.backends.siglip2 import Siglip2ScoringBackend
from services.trainer.runner import run_job
from tests.fixtures.trainer import tiny_fixture


class CudaSmoke(unittest.TestCase):
    def test_tiny_bf16_training_fp32_evaluation_and_cpu_scorer(self):
        self.assertTrue(torch.cuda.is_available())
        with tempfile.TemporaryDirectory(prefix="liuli-cuda-synthetic-") as temporary:
            root = Path(temporary)
            spec, rows = tiny_fixture(root, mode="train", device="cuda", precision="bfloat16",
                                      trainable_layers=-1, head_policy="expert")
            with patch.dict(os.environ, {"TRAINER_ALLOW_SYNTHETIC": "1"}):
                result = run_job(spec, root)
            fields = validate_completed(root, spec, result)
            report = json.loads((root / result["report_relpath"]).read_text())
            self.assertEqual(report["environment"]["training_precision"], "bfloat16")
            self.assertEqual(report["environment"]["evaluation_precision"], "float32")
            scorer = Siglip2ScoringBackend(root / result["bundle_relpath"], model_id=spec.model_key,
                                          allow_synthetic=True, expected_checkpoint_sha256=result["checkpoint_sha256"])
            try:
                scorer.load()
                self.assertEqual(scorer.identity.version, fields["metadata"]["inference_version"])
                for row in rows[-2:]:
                    self.assertEqual(scorer.predict((root / row["image"]).read_bytes())["score_band"], "90-100")
                self.assertEqual(report["test"]["full_eight_band"]["mixed"]["total"]["correct"], 0)
            finally:
                scorer.close()
