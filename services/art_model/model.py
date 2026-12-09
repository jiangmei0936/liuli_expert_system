"""Checkpoint-compatible NaFlex/attention/three-head ordinal implementation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from torchvision.transforms import ColorJitter, RandomAdjustSharpness, RandomHorizontalFlip, RandomRotation
from transformers import AutoImageProcessor, Siglip2VisionConfig, Siglip2VisionModel

from contracts.training import BANDS, LABEL_TO_ID, SOURCE_IDS
from contracts.training_artifacts import inference_version
from contracts.training_recipe import MODEL_FAMILY


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def confined(root: Path, relpath: str, prefixes: tuple[str, ...]) -> Path:
    if Path(relpath).is_absolute():
        raise ValueError("只接受受控目录内的相对路径")
    path = (root / relpath).resolve()
    if not any(path.is_relative_to(root.resolve() / prefix) for prefix in prefixes):
        raise ValueError("训练资产路径越界")
    return path


class Fusion(nn.Module):
    def __init__(self, hidden: int):
        super().__init__()
        self.q = nn.Linear(hidden, hidden)
        self.kv = nn.Linear(hidden, hidden)
        self.out_dim = hidden * 2

    def forward(self, global_feature, local_features):
        global_feature = F.normalize(global_feature, dim=-1)
        local_features = F.normalize(local_features, dim=-1)
        query = self.q(global_feature).unsqueeze(1)
        key_values = self.kv(local_features)
        attention = torch.softmax(query @ key_values.transpose(1, 2) / key_values.shape[-1] ** 0.5, dim=-1)
        return torch.cat([global_feature, (attention @ key_values).squeeze(1)], dim=-1)


class ArtworkModel(nn.Module):
    def __init__(self, vision_config: dict, head_hidden: int = 512, head_dropout: float = 0.3):
        super().__init__()
        config = Siglip2VisionConfig(**vision_config)
        config._attn_implementation = "sdpa"
        self.vision_tower = Siglip2VisionModel(config)
        self.fusion_module = Fusion(config.hidden_size)
        self.heads = nn.ModuleList([
            nn.Sequential(
                nn.LayerNorm(self.fusion_module.out_dim), nn.Dropout(head_dropout),
                nn.Linear(self.fusion_module.out_dim, head_hidden), nn.GELU(),
                nn.Dropout(head_dropout * 2 / 3), nn.Linear(head_hidden, 7),
            ) for _ in range(3)
        ])

    def forward(self, **batch):
        global_feature = self.vision_tower(
            pixel_values=batch["global_pixel_values"],
            pixel_attention_mask=batch["global_pixel_attention_mask"],
            spatial_shapes=batch["global_spatial_shapes"],
        ).pooler_output
        tiles = batch["tile_pixel_values"]
        batch_size, count = tiles.shape[:2]
        local_features = self.vision_tower(
            pixel_values=tiles.reshape(batch_size * count, *tiles.shape[2:]),
            pixel_attention_mask=batch["tile_pixel_attention_mask"].reshape(batch_size * count, -1),
            spatial_shapes=batch["tile_spatial_shapes"].reshape(batch_size * count, 2),
        ).pooler_output.view(batch_size, count, -1)
        features = self.fusion_module(global_feature, local_features).float()
        return torch.stack([head(features) for head in self.heads], dim=1)


def make_tiles(image: Image.Image, grid: int, overlap: float):
    if grid == 1:
        return [image]
    width, height = image.size
    tile_width, tile_height = width / grid, height / grid
    margin_x, margin_y = int(tile_width * overlap), int(tile_height * overlap)
    return [
        image.crop((
            max(0, int(j * tile_width - margin_x)), max(0, int(i * tile_height - margin_y)),
            min(width, int((j + 1) * tile_width + margin_x)),
            min(height, int((i + 1) * tile_height + margin_y)),
        )) for i in range(grid) for j in range(grid)
    ]


def prepare_image(image, processor, profile: dict, augment: bool = False) -> dict:
    transforms = [
        RandomHorizontalFlip(p=0.3), RandomRotation(7, fill=128),
        ColorJitter(brightness=0.15, contrast=0.15, saturation=0.15),
        RandomAdjustSharpness(2, p=0.3),
    ] if augment else []

    def prepare(part, budget):
        for transform in transforms:
            part = transform(part)
        processed = processor(images=part, return_tensors="pt", max_num_patches=budget)
        return {key: value[0] for key, value in processed.items()}

    global_view = prepare(image, profile["global_patches"])
    tiles = make_tiles(image, profile["grid"], profile["overlap"])
    local_views = [prepare(tile, profile["tile_patches"]) for tile in tiles]
    return {
        **{"global_" + key: value for key, value in global_view.items()},
        **{"tile_" + key: torch.stack([view[key] for view in local_views]) for key in global_view},
    }


def collate_images(items: list[dict]) -> dict:
    result = {}
    for prefix, axis in (("global", 0), ("tile", 1)):
        target = max(item[prefix + "_pixel_values"].shape[axis] for item in items)
        for suffix in ("pixel_values", "pixel_attention_mask", "spatial_shapes"):
            key = prefix + "_" + suffix
            tensors = []
            for item in items:
                tensor = item[key]
                if suffix != "spatial_shapes" and tensor.shape[axis] < target:
                    shape = list(tensor.shape)
                    shape[axis] = target - tensor.shape[axis]
                    tensor = torch.cat([tensor, torch.zeros(shape, dtype=tensor.dtype)], dim=axis)
                tensors.append(tensor)
            result[key] = torch.stack(tensors)
    return result


def runtime_profile(bundle: dict) -> dict:
    if bundle.get("family") == MODEL_FAMILY:
        result = dict(bundle["runtime"])
    elif bundle.get("output") == "eight_band_ordinal":
        args = bundle["source_summary"]["args"]
        if (args["fusion"], args["head"], args["backbone_kind"], args["num_heads"]) != ("attn", "ordinal", "naflex", 3):
            raise ValueError("初始模型不是受支持的三来源 NaFlex attention ordinal 模型")
        result = {
            "grid": args["grid"], "overlap": args["overlap"], "head_hidden": args["head_hidden"],
            "head_dropout": args["head_dropout"], "global_patches": args["max_patches_global"],
            "tile_patches": args["max_patches_tile"], "head_policy": "expert",
        }
    else:
        raise ValueError("不支持的模型包，不猜测 checkpoint 架构")
    if not 1 <= result["grid"] <= 3 or not 0 <= result["overlap"] <= 0.25:
        raise ValueError("模型预处理配置无效")
    if any(not 1 <= result[name] <= 1024 for name in ("global_patches", "tile_patches")):
        raise ValueError("模型 patch 预算越界")
    if result["head_policy"] not in (*SOURCE_IDS, "mean_logits"):
        raise ValueError("模型推理来源策略无效")
    if result.setdefault("inference_precision", "float32") != "float32":
        raise ValueError("本模型配方只支持 float32 的固定推理与评估口径")
    return result


def load_bundle(directory: Path, expected_sha256: str | None = None):
    torch.set_float32_matmul_precision("highest")
    bundle = json.loads((directory / "bundle.json").read_text())
    profile = runtime_profile(bundle)
    checkpoint = directory / "best.pt"
    digest = sha256(checkpoint)
    if expected_sha256 and digest != expected_sha256:
        raise ValueError("模型权重校验失败")
    backbone = directory / "backbone"
    config = json.loads((backbone / "config.json").read_text())
    vision_config = config.get("vision_config", config)
    if vision_config.get("model_type", "siglip2_vision_model") != "siglip2_vision_model":
        raise ValueError("不支持的视觉骨干")
    model = ArtworkModel(vision_config, profile["head_hidden"], profile["head_dropout"])
    state = torch.load(checkpoint, map_location="cpu", weights_only=True)
    if state.get("label2id") != LABEL_TO_ID or state.get("head") != "ordinal":
        raise ValueError("checkpoint 的八档 ID 或序数头契约不一致")
    if state.get("backbone_kind") != "naflex":
        raise ValueError("checkpoint 不是 NaFlex")
    model.load_state_dict(state["model"], strict=True)
    processor = AutoImageProcessor.from_pretrained(str(backbone), local_files_only=True, use_fast=True)
    return model, processor, profile, bundle, digest


def policy_logits(all_logits: torch.Tensor, policy: str) -> torch.Tensor:
    if all_logits.ndim != 3 or tuple(all_logits.shape[1:]) != (3, 7):
        raise ValueError("模型输出必须为 [N,3,7]")
    if policy == "mean_logits":
        return all_logits.mean(dim=1)
    return all_logits[:, SOURCE_IDS[policy], :]


def ordinal_ids(logits: torch.Tensor) -> torch.Tensor:
    if not bool(torch.isfinite(logits).all()):
        raise ValueError("模型输出含非有限值，不能将异常值解码为高分")
    return (logits > 0).sum(dim=-1)


def weighted_ordinal_loss(logits, soft, weights):
    cumulative = torch.stack([soft[:, index + 1:].sum(-1) for index in range(7)], dim=-1).clamp(0, 1)
    per_sample = F.binary_cross_entropy_with_logits(logits.float(), cumulative.float(), reduction="none").mean(-1)
    # Absolute sample confidence; unlike the historical trainer, never normalize by this batch's mean weight.
    return (per_sample * weights).mean()


def configure_trainable(model: ArtworkModel, layers: int):
    blocks = model.vision_tower.vision_model.encoder.layers
    if layers > len(blocks) or layers < -1:
        raise ValueError("可训练骨干层数超出当前模型")
    for parameter in model.vision_tower.parameters():
        parameter.requires_grad = layers == -1
    if layers > 0:
        for block in blocks[-layers:]:
            block.requires_grad_(True)
        model.vision_tower.vision_model.post_layernorm.requires_grad_(True)
        model.vision_tower.vision_model.head.requires_grad_(True)
