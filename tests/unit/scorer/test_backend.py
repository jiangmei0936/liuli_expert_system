"""TorchScoringBackend 管道测试：stub torch/transformers/network，无真实权重/网络。

只验证接线：资产检查、选项解析、权重只载一次、envelope 形状、关闭语义。
数值正确性由 lead 的 parity 验证负责，不在此断言。
"""

from __future__ import annotations

import io
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from services.scorer import settings
from services.scorer.backends.bands import COARSE5_LABELS
from services.scorer.backends.torch_model import TorchScoringBackend


def _png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (120, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


class _FT:
    """极简假张量：只覆盖 backend 用到的运算。"""

    def __init__(self, values, finite=True):
        self.values = list(values)
        self._finite = finite

    def item(self):
        return self.values[0]

    def all(self):
        return _FT([1.0 if self._finite else 0.0])

    def argmax(self, dim=-1):
        best = max(range(len(self.values)), key=lambda i: self.values[i])
        return _FT([float(best)])

    def __add__(self, other):
        return _FT(
            [a + b for a, b in zip(self.values, other.values)],
            self._finite and other._finite,
        )

    def __truediv__(self, n):
        return _FT([v / n for v in self.values], self._finite)

    def to(self, device):
        return self


class _FakeModel:
    instances = 0

    def __init__(self, backbone):
        _FakeModel.instances += 1
        self.backbone = backbone
        self.to_calls = []
        self.eval_calls = 0
        self.forward_calls = 0
        self._logits = _FT([0.1, 0.2, 0.9, 0.0, 0.0])
        self._raw = 87.5

    def to(self, device):
        self.to_calls.append(device)
        return self

    def eval(self):
        self.eval_calls += 1

    def __call__(self, pixels):
        self.forward_calls += 1
        return self._logits, _FT([self._raw])


class TorchStubs:
    """sys.modules 假模块：torch / transformers / services.scorer.backends.network。"""

    def __init__(self, state=None):
        self.torch = types.ModuleType("torch")
        self.torch.cuda = types.SimpleNamespace(is_available=lambda: False)
        self.torch.load_calls = []
        self.torch.thread_calls = []
        self.torch.set_num_threads = self.torch.thread_calls.append
        self.torch.load = lambda *a, **kw: (
            self.torch.load_calls.append((a, kw)) or state
        )
        self.torch.isfinite = lambda t: _FT([0.0], finite=t._finite)
        self.torch.no_grad = lambda: _NopCtx()

        self.transformers = types.ModuleType("transformers")
        self.processor_calls = []

        class Proc:
            def __call__(self, images, return_tensors="pt"):
                self_outer.processor_calls.append(images)
                return {"pixel_values": _FT([0.0])}

        self_outer = self
        self.transformers.CLIPImageProcessor = types.SimpleNamespace(
            from_pretrained=lambda *a, **kw: Proc()
        )

        self.network = types.ModuleType("services.scorer.backends.network")
        self.network.ScoreModel = _FakeModel
        self.load_weights_calls = []
        self.network.load_weights = lambda m, s: self.load_weights_calls.append(
            (m.backbone, len(s))
        )

        self.modules = {
            "torch": self.torch,
            "transformers": self.transformers,
            "services.scorer.backends.network": self.network,
        }


class _NopCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _state(**over):
    state = {
        "use_high_head": False,
        "coarse5": list(COARSE5_LABELS),
        "model": {"w": 1},
    }
    state.update(over)
    return state


class TorchBackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.assets = Path(self.tmp.name)
        (self.assets / "best.pt").write_bytes(b"ckpt")
        (self.assets / "backbone").mkdir()
        (self.assets / "backbone" / "config.json").write_text("{}", "utf-8")
        (self.assets / "backbone" / "preprocessor_config.json").write_text(
            "{}", "utf-8"
        )
        _FakeModel.instances = 0

    def _install(self, state=None, **env_over):
        stubs = TorchStubs(state if state is not None else _state())
        patcher = mock.patch.dict(sys.modules, stubs.modules)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, value in {
            "checkpoint_path": lambda: self.assets / "best.pt",
            "backbone_path": lambda: self.assets / "backbone",
            "model_device": lambda: "cpu",
            "model_tta": lambda: True,
            "model_threads": lambda: 4,
            "model_id": lambda: "art-score-clip",
            **env_over,
        }.items():
            p = mock.patch.object(settings, name, value)
            p.start()
            self.addCleanup(p.stop)
        return stubs

    def test_missing_assets_fails(self):
        stubs = self._install()
        (self.assets / "best.pt").unlink()
        with self.assertRaises(FileNotFoundError):
            TorchScoringBackend().load()

    def test_high_head_rejected(self):
        self._install(state=_state(use_high_head=True))
        with self.assertRaises(ValueError):
            TorchScoringBackend().load()

    def test_coarse5_mismatch_rejected(self):
        self._install(state=_state(coarse5=["x"]))
        with self.assertRaises(ValueError):
            TorchScoringBackend().load()

    def test_load_once_and_evaluate_shape(self):
        stubs = self._install()
        backend = TorchScoringBackend()
        backend.load()
        backend.load()  # 幂等
        self.assertEqual(len(stubs.torch.load_calls), 1)
        self.assertEqual(_FakeModel.instances, 1)
        self.assertEqual(stubs.torch.thread_calls, [4])
        image_url, result = backend.evaluate(
            _png_bytes(), filename="x.png", user_id="u"
        )
        self.assertEqual(image_url, "")
        data = result["data"]
        self.assertEqual(data["score"]["total"], 87.5)
        self.assertEqual(data["total_score"]["label"], "85-89")
        self.assertEqual(data["prediction"]["pred_coarse5"], "70-79")
        self.assertTrue(
            backend.identity.version.startswith("sha256:"), backend.identity
        )
        self.assertEqual(backend.identity.id, "art-score-clip")
        # TTA=1：原图 + 镜像两个 view
        self.assertEqual(len(stubs.processor_calls), 2)
        backend.close()
        self.assertIsNone(backend._model)
        with self.assertRaises(RuntimeError):
            backend.evaluate(b"x", filename="x", user_id="u")

    def test_tta_off_single_view(self):
        stubs = self._install(model_tta=lambda: False)
        backend = TorchScoringBackend()
        backend.load()
        backend.evaluate(_png_bytes(), filename="x", user_id="u")
        self.assertEqual(len(stubs.processor_calls), 1)

    def test_nan_logits_rejected(self):
        stubs = self._install()
        backend = TorchScoringBackend()
        backend.load()
        model = backend._model
        model._logits = _FT([float("nan")] * 5, finite=False)
        model._raw = 3.0
        with self.assertRaisesRegex(ValueError, "non-finite classification"):
            backend.predict(_png_bytes())

    def test_cuda_unavailable_rejected(self):
        self._install(model_device=lambda: "cuda")
        with self.assertRaises(RuntimeError):
            TorchScoringBackend().load()


if __name__ == "__main__":
    unittest.main()
