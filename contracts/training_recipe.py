"""Versioned, bounded recipes shared by Web and the independent Trainer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RECIPE_VERSION = "ordinal8-soft-v1"
POLICIES = ("expert", "yuanlun", "dir_other", "mean_logits")
MODEL_FAMILY = "siglip2_ordinal8_multisource"


class TrainingRecipe(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    version: Literal["ordinal8-soft-v1"] = RECIPE_VERSION
    epochs: int = Field(default=6, ge=1, le=100, strict=True)
    batch_size: int = Field(default=2, ge=1, le=32, strict=True)
    eval_batch_size: int = Field(default=2, ge=1, le=32, strict=True)
    accumulation_steps: int = Field(default=2, ge=1, le=64, strict=True)
    learning_rate: float = Field(default=3e-5, ge=1e-7, le=1e-3, strict=True)
    weight_decay: float = Field(default=0.02, ge=0, le=1, strict=True)
    warmup_ratio: float = Field(default=0.05, ge=0, le=0.5, strict=True)
    patience: int = Field(default=2, ge=0, le=20, strict=True)
    max_grad_norm: float = Field(default=1, ge=0.1, le=10, strict=True)
    trainable_layers: int = Field(default=0, ge=-1, le=64, strict=True)
    head_dropout: float = Field(default=0.3, ge=0, le=0.7, strict=True)
    head_policy: Literal["expert", "yuanlun", "dir_other", "mean_logits", "select_on_validation"] = "select_on_validation"
    global_patches: Literal[64, 144, 256, 576, 1024] = 576
    tile_patches: Literal[64, 144, 256, 576, 1024] = 1024
    grid: int = Field(default=2, ge=1, le=3, strict=True)
    overlap: float = Field(default=0.15, ge=0, le=0.25, strict=True)
    augmentation: Literal["none", "art"] = "art"
    seed: int = Field(default=42, ge=0, lt=2**32, strict=True)
    num_workers: int = Field(default=2, ge=0, le=8, strict=True)
    cpu_threads: int = Field(default=2, ge=1, le=8, strict=True)
    device: Literal["cpu", "cuda"] = "cuda"
    precision: Literal["float32", "bfloat16"] = "bfloat16"

    @model_validator(mode="after")
    def supported_precision(self):
        if self.device == "cpu" and self.precision != "float32":
            raise ValueError("CPU 任务必须明确选择 float32；不自动回退计算设备")
        return self


class DatasetInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    manifest_relpath: str = Field(min_length=1, max_length=500)
    manifest_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    bundle_relpath: str = Field(min_length=1, max_length=500)
    checkpoint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class TrainingJobSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1] = 1
    id: str = Field(pattern=r"^train_[0-9a-f]{32}$")
    mode: Literal["train", "evaluate"] = "train"
    dataset: DatasetInput
    initial_model: ModelInput
    recipe: TrainingRecipe

    @property
    def model_key(self) -> str:
        return "model_" + self.id.removeprefix("train_")

    @property
    def output_relpath(self) -> str:
        return "training/runs/" + self.id
