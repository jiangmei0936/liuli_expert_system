"""ScorerEngine 生命周期：失败清理、身份采纳、重复 load 无操作、close 一次。"""

from __future__ import annotations

import unittest
from unittest import mock

from contracts.scoring import ModelIdentity
from services.scorer.engine import BackendBusy, BackendUnavailable, ScorerEngine

_ID = ModelIdentity(id="m", version="v1")


class _Backend:
    def __init__(self, *, fail=False, identity=None):
        self.loads = 0
        self.closes = 0
        self.evals = 0
        self._fail = fail
        self.identity = identity

    def load(self):
        self.loads += 1
        if self._fail:
            raise RuntimeError("init boom")

    def evaluate(self, raw, **kw):
        self.evals += 1
        return "u", {"ok": True}

    def close(self):
        self.closes += 1


class EngineLifecycleTests(unittest.TestCase):
    def test_failed_load_closes_partial_backend(self):
        backend = _Backend(fail=True)
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=1)
        engine.load()
        self.assertFalse(engine.ready)
        self.assertEqual(backend.loads, 1)
        self.assertEqual(backend.closes, 1)
        self.assertIn("init boom", engine.init_error)
        with self.assertRaises(BackendUnavailable):
            engine.evaluate(b"x", filename="f", user_id="u")

    def test_repeated_load_noop_when_ready(self):
        backend = _Backend()
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=1)
        engine.load()
        engine.load()
        self.assertEqual(backend.loads, 1)

    def test_invalid_backend_identity_keeps_unready(self):
        # 身份不合契约（缺 version）：引擎不就绪、清理后端、有界 init_error，
        # 而不是让校验异常逃出 load 击穿 lifespan
        backend = _Backend(identity={"id": "m"})  # 缺 version
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=1)
        engine.load()
        self.assertFalse(engine.ready)
        self.assertEqual(backend.closes, 1)
        self.assertTrue(engine.init_error)
        self.assertLessEqual(len(engine.init_error), 500)
        with self.assertRaises(BackendUnavailable):
            engine.evaluate(b"x", filename="f", user_id="u")

    def test_engine_adopts_backend_identity(self):
        # load 成功后引擎对外身份换成后端自报的 checkpoint 指纹
        backend = _Backend(identity=ModelIdentity(id="art-score-clip", version="sha256:abc"))
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=1)
        engine.load()
        self.assertEqual(engine.identity.id, "art-score-clip")
        self.assertEqual(engine.identity.version, "sha256:abc")

    def test_close_once_after_evaluations(self):
        backend = _Backend()
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=2)
        engine.load()
        for _ in range(2):
            engine.evaluate(b"x", filename="f", user_id="u")
        self.assertEqual(backend.evals, 2)
        self.assertEqual(engine.in_flight, 0)
        engine.close()
        engine.close()
        self.assertEqual(backend.closes, 1)

    def test_busy_when_slots_full(self):
        backend = _Backend()
        engine = ScorerEngine(lambda: backend, identity=_ID, max_concurrency=1)
        engine.load()
        engine._slots = mock.Mock()
        engine._slots.acquire.return_value = False
        with self.assertRaises(BackendBusy):
            engine.evaluate(b"x", filename="f", user_id="u")


if __name__ == "__main__":
    unittest.main()
