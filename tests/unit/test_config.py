"""app.config 环境优先级：隔离解释器 + 临时夹具项目，不读真实 .env。

每个用例把真实的 ``app/config.py`` 拷进临时项目根，配一份只含合成标记的
``.env``，再用 ``python -c`` 起干净解释器跑断言。
子进程只打印 PASS / FAIL 摘要，绝不回显任何值。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_SRC = REPO_ROOT / "app" / "config.py"

# 夹具 env 文件里的合成标记
_PROJECT_ENV = """\
SHARED=project-value
PROJECT_ONLY=1111
PROJ_ONLY=from-project
"""


class FixtureProject:
    """临时项目：拷真实 config.py + 合成项目 .env + 必要的目录骨架。

    内置 runtime 已移除：夹具不再造 runtime/art_eval.env，平台配置只有
    进程环境 > 项目 .env 两级。
    """

    def __init__(self, root: Path):
        self.root = root
        (root / "app").mkdir(parents=True)
        shutil.copy2(CONFIG_SRC, root / "app" / "config.py")
        (root / "app" / "__init__.py").write_text("", encoding="utf-8")
        (root / ".env").write_text(_PROJECT_ENV, encoding="utf-8")

    def env(self, extra=None):
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", "/tmp"),
            "PYTHONPATH": str(self.root),
        }
        if extra:
            env.update(extra)
        return env

    def run(self, code: str, extra_env=None) -> str:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(self.root),
            env=self.env(extra_env),
            capture_output=True,
            text=True,
            timeout=60,
        )
        return (proc.stdout + proc.stderr).strip()


class ConfigPrecedenceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fx = FixtureProject(Path(self._tmp.name))

    def test_process_env_beats_project(self):
        code = (
            "import os\n"
            "from app.config import bootstrap_env\n"
            "bootstrap_env()\n"
            "print('PASS' if os.getenv('SHARED') == 'process-value' else 'FAIL')\n"
        )
        self.assertEqual(
            self.fx.run(code, {"SHARED": "process-value"}), "PASS"
        )

    def test_default_bootstrap_loads_only_project_env(self):
        # 平台 bootstrap 只读项目 .env；不存在的 runtime env 不再参与加载
        code = (
            "import os\n"
            "from app.config import bootstrap_env\n"
            "bootstrap_env()\n"
            "ok = os.getenv('SHARED') == 'project-value'\n"
            "ok = ok and os.getenv('PROJECT_ONLY') == '1111'\n"
            "print('PASS' if ok else 'FAIL')\n"
        )
        self.assertEqual(self.fx.run(code), "PASS")

    def test_platform_paths_default_under_fixture_root(self):
        code = (
            "from app.config import DATA_DIR, DB_PATH, ROOT, SCORES_DIR\n"
            "ok = (DATA_DIR == ROOT / 'data'\n"
            "      and DB_PATH == ROOT / 'data' / 'app.db'\n"
            "      and SCORES_DIR == ROOT / 'data' / 'scores')\n"
            "print('PASS' if ok else 'FAIL')\n"
        )
        self.assertEqual(self.fx.run(code), "PASS")

    def test_stale_generation_and_runtime_env_ignored(self):
        # 遗留 GENERATION_ENABLED/ART_EVAL_* 变量不再影响平台 bootstrap：
        # 不改 sys.path、不校验不存在的路径
        code = (
            "import os, sys\n"
            "before = list(sys.path)\n"
            "from app.config import bootstrap_env\n"
            "bootstrap_env()\n"
            "ok = sys.path == before\n"
            "ok = ok and not hasattr(__import__('app.config', fromlist=['x']), 'ART_EVAL_APP')\n"
            "print('PASS' if ok else 'FAIL')\n"
        )
        extra = {
            "GENERATION_ENABLED": "1",
            "ART_EVAL_ROOT": "/definitely/not/here",
            "ART_EVAL_APP": "/definitely/not/here/app",
            "ART_EVAL_ENV": "/definitely/not/here/art_eval.env",
        }
        self.assertEqual(self.fx.run(code, extra), "PASS")

    def test_bootstrap_does_not_change_sys_path(self):
        code = (
            "import sys\n"
            "before = list(sys.path)\n"
            "from app.config import bootstrap_env\n"
            "bootstrap_env()\n"
            "print('PASS' if sys.path == before else 'FAIL')\n"
        )
        self.assertEqual(self.fx.run(code), "PASS")

    def test_bootstrap_repeat_does_not_clobber(self):
        # 重复 bootstrap 不得覆盖进程值
        code = (
            "import os\n"
            "os.environ['SHARED'] = 'process-value'\n"
            "from app.config import bootstrap_env\n"
            "bootstrap_env()\n"
            "bootstrap_env()\n"
            "ok = os.getenv('SHARED') == 'process-value'\n"
            "ok = ok and os.getenv('PROJECT_ONLY') == '1111'\n"
            "print('PASS' if ok else 'FAIL')\n"
        )
        self.assertEqual(self.fx.run(code), "PASS")


if __name__ == "__main__":
    unittest.main()
