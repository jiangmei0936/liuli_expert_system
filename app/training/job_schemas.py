"""训练任务路由的请求模型：领域字段之外不允许任何额外键。"""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class JobCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dataset_id: str = Field(min_length=1, max_length=100)
    initial_model_id: str = Field(min_length=1, max_length=100)
    mode: Literal["train", "evaluate"] = "train"
    recipe: Optional[dict] = None  # 由 contracts.TrainingRecipe 做真正的领域校验
