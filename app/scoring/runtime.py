"""兼容入口：``run_local_evaluation`` 现在经 HTTP 评分服务执行。

模型仅由独立 scorer 服务（``services/scorer`` 原生 .pt 后端）加载；本兼容入口不加载旧 runtime。
本模块仅为旧调用方与 ``python -m app.scoring`` CLI 保留函数签名，不 import
``services`` / ``agent`` / ``gateway`` / ``torch``，也不起子进程。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Tuple

from app.config import bootstrap_env
from app.scoring import service


def run_local_evaluation(path: Path, *, user_id: str) -> Tuple[str, Dict[str, Any]]:
    """经活动评分服务端点评分，返回 (image_url, 结构化结果)。"""
    bootstrap_env()
    envelope = service.request_score(Path(path).resolve(), user_id=user_id)
    return envelope.image_url, envelope.result
