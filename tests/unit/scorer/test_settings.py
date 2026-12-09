"""scorer settings.py 的 env-only 解析：默认值、严格校验、路径锚定。"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from services.scorer import settings


class ScorerSettingsTests(unittest.TestCase):
    """env-only 配置解析：默认值、严格校验、相对路径锚定 ROOT。"""

    def _env(self, **kv):
        clean = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("SCORER_")
        }
        clean.update(kv)
        return mock.patch.dict(os.environ, clean, clear=True)

    def test_defaults(self):
        with self._env():
            self.assertEqual(
                settings.checkpoint_path(),
                settings.ROOT / "data" / "scorer" / "model" / "best.pt",
            )
            self.assertEqual(
                settings.backbone_path(),
                settings.ROOT / "data" / "scorer" / "model" / "backbone",
            )
            self.assertEqual(settings.model_device(), "cpu")
            self.assertTrue(settings.model_tta())
            self.assertEqual(settings.model_threads(), 2)
            self.assertEqual(settings.model_id(), "art-score-clip")
            self.assertEqual(settings.max_concurrency(), 2)
            self.assertEqual(settings.api_token(), "")

    def test_device_only_cpu_or_cuda(self):
        with self._env(SCORER_DEVICE="tpu"):
            with self.assertRaises(RuntimeError):
                settings.model_device()
        with self._env(SCORER_DEVICE="cuda"):
            self.assertEqual(settings.model_device(), "cuda")

    def test_tta_strict_parse(self):
        for raw, expected in (
            ("1", True), ("true", True), ("yes", True), ("on", True),
            ("0", False), ("false", False), ("no", False), ("off", False),
        ):
            with self._env(SCORER_TTA=raw):
                self.assertIs(settings.model_tta(), expected)
        with self._env(SCORER_TTA="maybe"):
            with self.assertRaises(RuntimeError):
                settings.model_tta()

    def test_threads_positive_int(self):
        with self._env(SCORER_THREADS="0"):
            with self.assertRaises(RuntimeError):
                settings.model_threads()
        with self._env(SCORER_THREADS="abc"):
            with self.assertRaises(RuntimeError):
                settings.model_threads()
        with self._env(SCORER_THREADS="8"):
            self.assertEqual(settings.model_threads(), 8)

    def test_relative_paths_rooted_at_project_root(self):
        with self._env(
            SCORER_CHECKPOINT="models/x.pt", SCORER_BACKBONE="models/bb"
        ):
            self.assertEqual(
                settings.checkpoint_path(), (settings.ROOT / "models/x.pt")
            )
            self.assertEqual(
                settings.backbone_path(), (settings.ROOT / "models/bb")
            )


if __name__ == "__main__":
    unittest.main()
