"""评分服务 v1 HTTP 契约：平台与独立 scorer 双方共用的轻量 schema。

只依赖 pydantic，不 import 平台 ``app.*`` 或 runtime 包，scorer 镜像与平台
镜像各自 COPY 同一份。
"""

from __future__ import annotations

from typing import Any, Dict, Literal

from pydantic import BaseModel, ConfigDict, Field

API_VERSION = "1"


class ModelIdentity(BaseModel):
    """评分后端的部署身份：切换时平台按它锁定候选版本。"""

    model_config = ConfigDict(str_strip_whitespace=True)

    id: str = Field(min_length=1)
    version: str = Field(min_length=1)


class Readiness(BaseModel):
    """``GET /v1/ready`` 响应。``detail`` 是有界脱敏的就绪/失败说明。"""

    # 必填：未带版本的响应不能默认当成 v1 兼容
    api_version: Literal["1"]
    ready: bool
    model: ModelIdentity
    in_flight: int = Field(default=0, ge=0)
    detail: str = ""


class ScoreEnvelope(BaseModel):
    """``POST /v1/score`` 成功响应；``result`` 保持评画卡自由结构。"""

    # 必填：未带版本的响应不能默认当成 v1 兼容
    api_version: Literal["1"]
    model: ModelIdentity
    # 本地原生 .pt 后端不产出可访问 URL，返回空串；平台按本地原图展示
    image_url: str = ""
    result: Dict[str, Any]
