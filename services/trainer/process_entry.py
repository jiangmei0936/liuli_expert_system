"""runner 子进程的安全入口：父亡即退，只允许固定参数转发到本仓库 runner。

worker 以 ``RUNNER_PYTHON -m services.trainer.process_entry
--parent-pid <pid> --request <file> --data-dir <dir>`` 拉起本模块。
本模块不接受任意模块名/命令：参数表固定，转发目标固定为
``services.trainer.runner``，杜绝借入口执行任意代码。
"""

from __future__ import annotations

import ctypes
import os
import runpy
import signal
import sys

RUNNER_MODULE = "services.trainer.runner"
_EXPECTED_FLAGS = ("--parent-pid", "--request", "--data-dir")


def _parse(argv: list[str]) -> dict[str, str]:
    if len(argv) != len(_EXPECTED_FLAGS) * 2:
        raise SystemExit("process_entry 参数非法")
    pairs = dict(zip(argv[::2], argv[1::2]))
    if set(pairs) != set(_EXPECTED_FLAGS):
        raise SystemExit("process_entry 参数非法")
    return pairs


def _arm_parent_death(parent_pid: int) -> None:
    """Linux PR_SET_PDEATHSIG：worker 死亡时本进程收到 SIGTERM。

    守护承诺必须真实生效：非 Linux、libc 加载失败或 prctl 非零返回
    一律 fail-closed 退出，绝不带着失效的守护去跑 runner。
    """
    if not sys.platform.startswith("linux"):
        raise SystemExit("process_entry 仅支持 Linux 父亡守护")
    try:
        libc = ctypes.CDLL("libc.so.6")
        rc = libc.prctl(1, signal.SIGTERM, 0, 0, 0)  # PR_SET_PDEATHSIG
    except (OSError, AttributeError) as exc:
        raise SystemExit(f"父亡守护不可用：{type(exc).__name__}")
    if rc != 0:
        raise SystemExit("PR_SET_PDEATHSIG 失败")
    # prctl 生效前父进程可能已死（ppid 已变为 1）：立刻退出弥补竞态
    if os.getppid() != parent_pid:
        raise SystemExit(2)


def main() -> None:
    args = _parse(sys.argv[1:])
    try:
        parent = int(args["--parent-pid"])
    except ValueError:
        raise SystemExit("parent-pid 非法")
    if os.getppid() != parent:
        # 只允许 worker 亲生的子进程继续；错挂/复活现场一律拒绝执行
        raise SystemExit(2)
    _arm_parent_death(parent)
    sys.argv = [
        RUNNER_MODULE,
        "--request", args["--request"],
        "--data-dir", args["--data-dir"],
    ]
    runpy.run_module(RUNNER_MODULE, run_name="__main__")


if __name__ == "__main__":
    main()
