"""Band-only inference and identity boundary, using the tiny synthetic fixture."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app.scoring.results import build_result
from services.scorer.backends.siglip2 import Siglip2ScoringBackend
from tests.fixtures.trainer import tiny_fixture


class BandBackendTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="liuli-band-backend-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        tiny_fixture(self.root)
        self.bundle = self.root / "training/models/tiny"
        stream = io.BytesIO()
        Image.new("RGB", (32, 32), (12, 25, 60)).save(stream, "PNG")
        self.raw = stream.getvalue()

    def backend(self, **kwargs):
        backend = Siglip2ScoringBackend(self.bundle, model_id="siglip2-test", threads=1, **kwargs)
        self.addCleanup(backend.close)
        return backend

    def test_band_only_card_and_reused_instance(self):
        backend = self.backend(allow_synthetic=True)
        backend.load()
        original_model = backend._model
        _, card = backend.evaluate(self.raw, filename="test.png", user_id="qa")
        backend.load()
        self.assertIs(backend._model, original_model)
        self.assertEqual(card["data"]["total_score"]["label"], "90-100")
        self.assertIsNone(card["data"]["score"]["total"])
        self.assertFalse(card["data"]["metadata"]["point_score_available"])
        parsed = build_result("", card)
        self.assertEqual(parsed.status, "ready")
        self.assertEqual(parsed.score_label, "90-100")
        self.assertIsNone(parsed.score_total)

    def test_policy_changes_fingerprint_even_with_identical_weights(self):
        first = self.backend(allow_synthetic=True)
        first.load()
        old_version = first.identity.version
        path = self.bundle / "bundle.json"
        bundle = json.loads(path.read_text())
        bundle["runtime"]["head_policy"] = "yuanlun"
        path.write_text(json.dumps(bundle))
        second = self.backend(allow_synthetic=True)
        second.load()
        self.assertNotEqual(second.identity.version, old_version)
        self.assertEqual(second.predict(self.raw)["score_band"], "80-84")

    def test_synthetic_not_allowed_by_default(self):
        with self.assertRaises(ValueError):
            self.backend().load()
