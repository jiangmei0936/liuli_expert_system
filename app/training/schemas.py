"""管理员样本修订请求体；语义校验留给 catalog，这里只做形状约束。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class AnnotationRevisionIn(BaseModel):
    expected_annotation_id: str = Field(min_length=1, max_length=80)
    category: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=16)
    point_score: float | None = None
    quality_status: str = Field(default="valid", min_length=1, max_length=32)
    reason: str = Field(min_length=1, max_length=1000)
