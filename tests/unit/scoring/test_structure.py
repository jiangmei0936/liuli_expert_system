"""结构与门面兼容：无子进程、门面对象同一性、CLI 入口。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from app.scoring import legacy, preflight, results, runtime, service
from app.scoring.__main__ import main as cli_main
from app.scoring.models import ArtEvalError, ScoreResult

REPO_ROOT = Path(__file__).resolve().parents[3]


def _clean_env() -> dict:
    """子进程冒烟用的最小环境：不读宿主凭据。

    （--help / 纯 import 不联网也不校验路径。）
    """
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", "/tmp"),
    }


class StructuralTests(unittest.TestCase):
    def setUp(self):
        # 夹具项目：只拷 app/ + contracts/ 源码树，不带 .env / data / runtime ——
        # app.config 模块级 load_dotenv 只能读到夹具根的（不存在的）.env
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fixture = Path(self.tmp.name) / "proj"
        self.fixture.mkdir()
        for pkg in ("app", "contracts"):
            shutil.copytree(
                REPO_ROOT / pkg,
                self.fixture / pkg,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        self.assertFalse((self.fixture / ".env").exists())

    def test_platform_service_has_no_subprocess(self):
        # 平台侧不再拉起任何子进程：评分全部走 HTTP 到独立 scorer
        src = (REPO_ROOT / "app" / "scoring" / "service.py").read_text("utf-8")
        self.assertNotIn("subprocess", src)
        src = (REPO_ROOT / "app" / "scoring" / "__main__.py").read_text("utf-8")
        self.assertNotIn("subprocess.Popen", src)

    def test_art_eval_client_facade_reexports(self):
        import app.art_eval_client as facade

        self.assertIs(facade.score_image, service.score_image)
        self.assertIs(facade.health, service.health)
        self.assertIs(facade.build_result, results.build_result)
        self.assertIs(facade.ArtEvalError, ArtEvalError)
        self.assertIs(facade.ScoreResult, ScoreResult)
        self.assertIs(facade.REC_MARKER, legacy.REC_MARKER)
        self.assertIs(facade.parse_band_from_text, legacy.parse_band_from_text)

    def test_local_scoring_facade_forwards(self):
        import app.local_scoring as compat

        self.assertIs(compat.main, cli_main)
        self.assertIs(compat.run_local_evaluation, runtime.run_local_evaluation)
        self.assertIs(compat.run_preflight, preflight.run_preflight)

    def test_redact_facade_reexport(self):
        import app.common.redact as canon
        import app.redact as compat

        self.assertIs(compat.scrub, canon.scrub)

    def test_cli_help_both_entrypoints(self):
        # 新旧入口 --help 均应可用，且不触发真实 runtime import / 评分
        for module in ("app.scoring", "app.local_scoring"):
            proc = subprocess.run(
                [sys.executable, "-m", module, "--help"],
                cwd=str(self.fixture),
                env=_clean_env(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("--preflight", proc.stdout)

    def test_import_package_pulls_no_runtime_or_queue(self):
        # import app.scoring 不应拉起队列，也不应 import 外部 runtime 包
        code = (
            "import sys, app.scoring\n"
            "bad = [m for m in sys.modules\n"
            "       if m == 'app.scoring.queue'\n"
            "       or m.split('.')[0] in "
            "('agent', 'gateway', 'tasks', 'oss', 'common', 'auth')]\n"
            "print('PASS' if not bad else 'FAIL:' + ','.join(sorted(bad)))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(self.fixture),
            env=_clean_env(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.stdout.strip(), "PASS", proc.stderr)


if __name__ == "__main__":
    unittest.main()
