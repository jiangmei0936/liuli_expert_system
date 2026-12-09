"""Resident eight-band inference, with no invented continuous point score."""

from __future__ import annotations

import io
import threading
from pathlib import Path

import torch
from PIL import Image

from contracts.scoring import ModelIdentity
from contracts.training import BANDS
from services.art_model.model import (
    collate_images, inference_version, load_bundle, ordinal_ids, policy_logits, prepare_image,
)

SCORE_BAND_SCHEMA = "siglip2_8band_v1"


class Siglip2ScoringBackend:
    def __init__(self, bundle_dir: Path, *, model_id: str, device: str = "cpu",
                 threads: int = 2, allow_synthetic: bool = False,
                 expected_checkpoint_sha256: str | None = None):
        if device not in ("cpu", "cuda") or threads < 1:
            raise ValueError("无效的评分设备或线程数")
        self.bundle_dir = Path(bundle_dir).resolve()
        self.model_id, self.device, self.threads = model_id, device, threads
        self.allow_synthetic = allow_synthetic
        self.expected_checkpoint_sha256 = expected_checkpoint_sha256
        self.identity = None
        self._model = self._processor = self._profile = None
        self._lock = threading.Lock()

    def load(self):
        if self._model is not None:
            return
        if self.device == "cuda" and not torch.cuda.is_available():
            raise ValueError("CUDA 不可用，不自动更换评分设备")
        torch.set_num_threads(self.threads)
        model, processor, profile, bundle, digest = load_bundle(self.bundle_dir, self.expected_checkpoint_sha256)
        synthetic = bool(bundle.get("synthetic_only"))
        if synthetic and not self.allow_synthetic:
            raise ValueError("合成模型不能部署为正式评分服务")
        if not bundle.get("deployment_ready") and not (synthetic and self.allow_synthetic):
            raise ValueError("模型尚未完成固定推理策略评估，请先创建仅评估任务")
        model.float().to(self.device).eval()
        identity = ModelIdentity(id=self.model_id, version=inference_version(self.bundle_dir, profile, digest))
        self._model, self._processor, self._profile = model, processor, profile
        self.identity = identity

    def predict(self, raw: bytes) -> dict:
        if self._model is None:
            raise RuntimeError("八档模型尚未加载")
        if not raw or len(raw) > 20 * 1024 * 1024:
            raise ValueError("图片为空或超过 20 MiB")
        with Image.open(io.BytesIO(raw)) as source:
            if source.width * source.height > 100_000_000:
                raise ValueError("图片像素超过安全上限")
            image = source.convert("RGB")
        try:
            with self._lock, torch.inference_mode():
                item = prepare_image(image, self._processor, self._profile, augment=False)
                batch = {key: tensor.to(self.device) for key, tensor in collate_images([item]).items()}
                all_logits = self._model(**batch)
                selected = policy_logits(all_logits, self._profile["head_policy"])
                label_id = int(ordinal_ids(selected).item())
            return {
                "label_id": label_id, "score_band": BANDS[label_id],
                "head_policy": self._profile["head_policy"], "inference_precision": "float32",
                "point_score": None, "tta": False,
            }
        finally:
            image.close()

    def evaluate(self, raw: bytes, *, filename: str, user_id: str):
        prediction = self.predict(raw)
        return "", {
            "status_code": 200, "success": True,
            "data": {
                "score": {"total": None},
                "total_score": {"label": prediction["score_band"]},
                "metadata": {
                    "model_version": self.identity.version, "score_band_schema": SCORE_BAND_SCHEMA,
                    "score_kind": "eight_band", "point_score_available": False,
                    "inference_policy": self._profile["head_policy"], "tta": False,
                },
                "prediction": prediction,
            },
        }

    def close(self):
        self._model = self._processor = self._profile = None
