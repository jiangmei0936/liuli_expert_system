"""平台侧评分服务客户端配置（只读进程 env，不落库）。"""

from __future__ import annotations

import os
from pathlib import Path

from app.config import DATA_DIR, ROOT

DEFAULT_SERVICE_URL = "http://scorer:8011"


def default_service_url() -> str:
    text = (os.environ.get("SCORING_SERVICE_URL") or "").strip()
    return text or DEFAULT_SERVICE_URL


def service_token() -> str:
    """平台到评分服务的共享 Bearer 令牌；只进请求头，不落盘不回显。"""
    token = (os.environ.get("SCORING_SERVICE_TOKEN") or "").strip()
    if token:
        return token
    token_file = (os.environ.get("SCORING_SERVICE_TOKEN_FILE") or "").strip()
    if not token_file:
        return ""
    # 令牌文件配置了就必须存在且非空：fail closed，不回显内容
    try:
        lines = [
            line.strip()
            for line in Path(token_file).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    except OSError as exc:
        raise RuntimeError("SCORING_SERVICE_TOKEN_FILE 无法读取") from exc
    if not lines:
        raise RuntimeError("SCORING_SERVICE_TOKEN_FILE 为空")
    return lines[0]


def backend_file() -> Path:
    """活动端点选择文件；SCORING_BACKEND_FILE 覆盖（测试用临时文件）。"""
    override = (os.environ.get("SCORING_BACKEND_FILE") or "").strip()
    if not override:
        return DATA_DIR / "config" / "scoring_backend.json"
    path = Path(override)
    return path if path.is_absolute() else ROOT / path
