"""P2 请求体：反馈核实与数据版本发布的路由入参形状，数值边界在这里收窄。"""

from __future__ import annotations

from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class AdjudicateBody(BaseModel):
    expected_seq: int = Field(ge=0)
    state: str
    category: Optional[str] = None
    label: Optional[str] = None
    point_score: Optional[float] = None
    reason: str = Field(min_length=1, max_length=1000)


class SelectionPreviewBody(BaseModel):
    """选样本预览：filters 和 sample_ids 二选一，filters 键沿用样本库白名单。"""

    filters: Optional[Dict[str, object]] = None
    sample_ids: Optional[List[str]] = Field(default=None, min_length=1, max_length=100_000)


class SplitRatios(BaseModel):
    train: float = Field(ge=0.0, le=1.0)
    val: float = Field(ge=0.0, le=1.0)
    test: float = Field(ge=0.0, le=1.0)


class PublishBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    sample_ids: List[str] = Field(min_length=1, max_length=100_000)
    mode: str = "preserve"
    ratios: SplitRatios = Field(default_factory=lambda: SplitRatios(train=0.8, val=0.1, test=0.1))
    seed: int = Field(default=42, ge=0, lt=2**32)
    protect_b0_test: bool = True
    overrides: Optional[Dict[str, str]] = None
    parent_id: str = "B0"
