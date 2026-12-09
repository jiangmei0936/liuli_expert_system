"""兼容入口：预检改为查询活动评分服务 ``/v1/ready``。

本地 runtime/依赖/凭据检查是评分服务自己的启动职责；平台只问就绪状态。
就绪口径与 ``service.health`` 完全一致（含固化端点的模型身份校验），
不 import ``services`` / runtime 包。
"""

from __future__ import annotations

from typing import Any, Dict

from app.scoring import service


def run_preflight() -> Dict[str, Any]:
    """返回 ``{"ok","detail","model"}``；失败 detail 已脱敏有界。"""
    report = service.health()
    return {
        "ok": report["ok"],
        "detail": report["detail"],
        "model": report.get("model", {}),
    }
