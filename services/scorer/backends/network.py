"""CLIP vision + five-class and raw-score heads from the original training model."""

from __future__ import annotations

import torch
from torch import nn
from transformers import CLIPVisionConfig, CLIPVisionModel


class ScoreModel(nn.Module):
    def __init__(self, backbone: str):
        super().__init__()
        config = CLIPVisionConfig.from_pretrained(backbone, local_files_only=True)
        # Checkpoints contain the complete vision transformer. No hub/pretrained
        # weights are needed; the outer CLIPVisionModel only delegates forward.
        self.vision = CLIPVisionModel(config).vision_model
        dim = config.hidden_size
        self.cls_head = nn.Sequential(
            nn.Linear(dim, dim // 2),
            nn.GELU(),
            nn.Dropout(0.1),
            nn.Linear(dim // 2, 5),
        )
        self.reg_head = nn.Sequential(
            nn.Linear(dim, dim // 2),
            nn.GELU(),
            nn.Dropout(0.1),
            nn.Linear(dim // 2, 1),
        )

    def forward(self, pixel_values: torch.Tensor):
        features = self.vision(pixel_values=pixel_values).pooler_output
        return self.cls_head(features), self.reg_head(features).squeeze(-1)


def load_weights(model: ScoreModel, state: dict) -> None:
    """Support only the two known wrapper prefixes, always with strict loading."""
    normalized = {}
    for key, value in state.items():
        if key.startswith("vision.vision_model."):
            key = "vision." + key[len("vision.vision_model."):]
        if key in normalized:
            raise ValueError("Checkpoint contains duplicate normalized parameter names")
        normalized[key] = value
    model.load_state_dict(normalized, strict=True)
