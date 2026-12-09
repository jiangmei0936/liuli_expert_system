"""Trainer worker 服务的全部配置：只接受环境变量，不接受任何请求侧路径。"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

BIND = os.environ.get("TRAINER_BIND", "127.0.0.1")
PORT = int(os.environ.get("TRAINER_PORT", "8077"))

_raw_data_dir = os.environ.get("TRAINER_DATA_DIR")
if not _raw_data_dir:
    raise RuntimeError("TRAINER_DATA_DIR 必须指向训练数据根目录")
DATA_DIR = Path(_raw_data_dir).resolve()

TOKEN_FILE = os.environ.get("TRAINER_TOKEN_FILE", "")

# runner 子进程的解释器：主机模式下指向已验证训练 venv（torch/transformers），
# API 薄环境自身不含训练栈；容器内默认回退到 sys.executable。
RUNNER_PYTHON = os.environ.get("TRAINER_PYTHON") or sys.executable

REPO_ROOT = Path(__file__).resolve().parents[2]

# 日志截取上限：单任务最多回传 64KB，避免巨型 stdout 占满内存/网络
LOG_CAP_BYTES = 64 * 1024
# 取消标记写入后等待 runner 自查的宽限，再升级到终止信号
CANCEL_GRACE_SECONDS = float(os.environ.get("TRAINER_CANCEL_GRACE", "15"))
# runner 状态轮询间隔
POLL_SECONDS = 1.0

JOB_ID_RE = re.compile(r"^train_[0-9a-f]{32}$")


def safe_job_id(job_id: str) -> str:
    """URL 来的 id 只能用于派生路径，先冻结格式杜绝穿越。"""
    if not JOB_ID_RE.fullmatch(job_id or ""):
        raise ValueError("任务 ID 格式无效")
    return job_id


JOBS_DIRNAME = "training/jobs"


def tokens() -> set[str]:
    """Bearer 白名单：文件缺失或为空时拒绝一切，不放行匿名请求。"""
    if not TOKEN_FILE:
        return set()
    try:
        return {
            line.strip()
            for line in Path(TOKEN_FILE).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
    except OSError:
        return set()


def jobs_root() -> Path:
    return DATA_DIR / JOBS_DIRNAME


def _confined(root: Path, job_id: str) -> Path:
    # id 已被 safe_job_id 冻结；这里再防符号链接把派生路径引出允许的根
    base = root.resolve()
    path = (root / safe_job_id(job_id)).resolve()
    if not path.is_relative_to(base):
        raise ValueError("任务路径越界（符号链接逃逸）")
    return path


def job_dir(job_id: str) -> Path:
    return _confined(jobs_root(), job_id)


def run_dir(job_id: str) -> Path:
    return _confined(DATA_DIR / "training/runs", job_id)
