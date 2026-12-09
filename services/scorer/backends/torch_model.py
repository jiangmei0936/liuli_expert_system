"""Resident, offline local .pt inference. No legacy runtime or provider APIs."""

from __future__ import annotations

import hashlib
import io
import math
import threading
from typing import Any

from contracts.scoring import ModelIdentity
from services.scorer import settings
from services.scorer.backends.bands import COARSE5_LABELS, score_to_fine_band


class TorchScoringBackend:
    def __init__(self):
        self.identity = None
        self._model = None
        self._processor = None
        self._device = None
        self._tta = True
        self._lock = threading.Lock()

    def load(self) -> None:
        if self._model is not None:
            return
        import torch
        from transformers import CLIPImageProcessor

        from services.scorer.backends.network import ScoreModel, load_weights

        checkpoint = settings.checkpoint_path()
        backbone = settings.backbone_path()
        assets = [checkpoint, backbone / "config.json",
                  backbone / "preprocessor_config.json"]
        if not all(path.is_file() for path in assets):
            raise FileNotFoundError(
                "Local model requires best.pt and backbone/config.json, "
                "backbone/preprocessor_config.json"
            )
        device = settings.model_device()
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("SCORER_DEVICE=cuda but CUDA is unavailable")
        torch.set_num_threads(settings.model_threads())
        state = torch.load(checkpoint, map_location="cpu", weights_only=True)
        if state.get("use_high_head", False):
            raise ValueError("This checkpoint requires an unsupported high-score head")
        if list(state.get("coarse5", [])) != COARSE5_LABELS:
            raise ValueError("Checkpoint coarse5 labels do not match the model contract")
        model = ScoreModel(str(backbone))
        load_weights(model, state["model"])
        model.to(device)
        model.eval()
        processor = CLIPImageProcessor.from_pretrained(
            str(backbone), local_files_only=True
        )
        tta = settings.model_tta()
        digest = hashlib.sha256(b"clip-score-v1\0")
        for path in assets:
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(block)
        digest.update(b"\0tta=1" if tta else b"\0tta=0")
        self.identity = ModelIdentity(
            id=settings.model_id(), version="sha256:" + digest.hexdigest()
        )
        self._model, self._processor = model, processor
        self._device, self._tta = device, tta

    def predict(self, raw: bytes) -> dict[str, Any]:
        import torch
        from PIL import Image, ImageOps

        if self._model is None:
            raise RuntimeError("Local score model is not loaded")
        with Image.open(io.BytesIO(raw)) as source:
            image = source.convert("RGB")
        views = [image]
        if self._tta:
            views.append(ImageOps.mirror(image))
        try:
            # Same original+mirrored PIL views and arithmetic as the old local
            # model runner; no LLM adjustment, clipping, rounding or calibration.
            with self._lock, torch.no_grad():
                logits_sum = None
                raw_sum = 0.0
                for view in views:
                    pixels = self._processor(
                        images=view, return_tensors="pt"
                    )["pixel_values"].to(self._device)
                    logits, score = self._model(pixels)
                    logits_sum = logits if logits_sum is None else logits_sum + logits
                    raw_sum += float(score.item())
                total = raw_sum / len(views)
                mean_logits = logits_sum / len(views)
                if not bool(torch.isfinite(mean_logits).all().item()):
                    raise ValueError("Model returned non-finite classification logits")
                class_id = int(mean_logits.argmax(dim=-1).item())
            if not math.isfinite(total):
                raise ValueError("Model returned a non-finite score")
            return {
                "raw_total": total,
                "pred_coarse5": COARSE5_LABELS[class_id],
                "pred_fine_score_band": score_to_fine_band(total),
                "tta": self._tta,
            }
        finally:
            for view in views:
                view.close()

    def evaluate(self, raw: bytes, *, filename: str, user_id: str):
        prediction = self.predict(raw)
        label = prediction["pred_fine_score_band"]
        # Keep the platform's existing score-card envelope at the HTTP boundary.
        # The model does not identify artwork categories or generate comments.
        return "", {
            "status_code": 200,
            "success": True,
            "data": {
                "score": {"total": prediction["raw_total"]},
                "total_score": {"label": "" if label == "other" else label},
                "metadata": {
                    "model_version": self.identity.version,
                    "pred_coarse5": prediction["pred_coarse5"],
                    "tta": self._tta,
                },
                "prediction": prediction,
            },
        }

    def close(self) -> None:
        self._model = self._processor = self._device = None
