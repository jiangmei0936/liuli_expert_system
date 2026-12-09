"""Tiny random vision tower; never reads research assets or production databases."""

from __future__ import annotations

import json
from pathlib import Path

import torch
from PIL import Image
from transformers import Siglip2VisionConfig

from contracts.training import BANDS, CATEGORIES, LABEL_TO_ID, SOURCE_IDS, one_hot
from contracts.training_recipe import MODEL_FAMILY, TrainingJobSpec, TrainingRecipe
from services.art_model.model import ArtworkModel, canonical, sha256


def tiny_fixture(root: Path, mode="evaluate", suffix="1", **overrides):
    directory = root / "training/models/tiny"
    directory.mkdir(parents=True)
    backbone = directory / "backbone"
    backbone.mkdir()
    config = Siglip2VisionConfig(hidden_size=8, intermediate_size=16, num_hidden_layers=1,
                                num_attention_heads=2, patch_size=16, num_patches=4)
    (backbone / "config.json").write_text(config.to_json_string())
    (backbone / "preprocessor_config.json").write_text(canonical({
        "image_processor_type": "Siglip2ImageProcessorFast", "do_resize": True, "do_rescale": True,
        "do_normalize": True, "image_mean": [0.5] * 3, "image_std": [0.5] * 3,
        "patch_size": 16, "max_num_patches": 4, "resample": 2,
        "rescale_factor": 1 / 255,
    }))
    model = ArtworkModel(config.to_dict(), head_hidden=8, head_dropout=0)
    with torch.no_grad():
        for head, label_id in zip(model.heads, (2, 7, 0)):
            head[5].weight.zero_()
            head[5].bias.copy_(torch.tensor([8.0 if threshold < label_id else -8.0 for threshold in range(7)]))
    torch.save({"model": model.state_dict(), "label2id": LABEL_TO_ID, "head": "ordinal",
                "backbone_kind": "naflex"}, directory / "best.pt")
    (directory / "bundle.json").write_text(canonical({
        "family": MODEL_FAMILY, "synthetic_only": True, "deployment_ready": False,
        "runtime": {"grid": 1, "overlap": 0.15, "head_hidden": 8, "head_dropout": 0.0,
                    "global_patches": 4, "tile_patches": 4, "head_policy": "expert"},
    }))
    assets = root / "training/assets"
    assets.mkdir()
    rows = []
    for index in range(12):
        image = assets / f"image-{index}.png"
        Image.new("RGB", (32, 32), (10 + index, 20, 30)).save(image)
        label_id = index if index < 8 else (0 if index < 10 else 2)
        source = "expert" if index < 10 else "yuanlun"
        rows.append({
            "sample_id": f"sample-{index}", "annotation_id": f"annotation-{index}",
            "image": image.relative_to(root).as_posix(), "asset_sha256": sha256(image),
            "group_key": f"group-{index}", "category": CATEGORIES[0], "category_raw": CATEGORIES[0],
            "label": BANDS[label_id], "label_id": label_id, "point_score": None,
            "label_type": "BAND", "soft": one_hot(BANDS[label_id]), "weight": 1.0,
            "quality_status": "valid", "approval_status": "approved",
            "source_group": source, "src_id": SOURCE_IDS[source],
            "split": "train" if index < 8 else ("val" if index < 10 else "test"),
            "score_band_raw": BANDS[label_id],
        })
    manifest = root / "training/versions/tiny/manifest.jsonl"
    manifest.parent.mkdir(parents=True)
    manifest.write_text("".join(canonical(row) + "\n" for row in rows))
    values = dict(device="cpu", precision="float32", epochs=1, batch_size=2,
                  eval_batch_size=2, accumulation_steps=3, num_workers=0, cpu_threads=1,
                  learning_rate=1e-3, warmup_ratio=0.0, head_dropout=0.0,
                  augmentation="none", grid=1, global_patches=64, tile_patches=64)
    values.update(overrides)
    recipe = TrainingRecipe(**values)
    return TrainingJobSpec(
        id="train_" + suffix * 32, mode=mode,
        dataset={"id": "tiny", "manifest_relpath": manifest.relative_to(root).as_posix(),
                 "manifest_sha256": sha256(manifest)},
        initial_model={"id": "tiny", "bundle_relpath": directory.relative_to(root).as_posix(),
                       "checkpoint_sha256": sha256(directory / "best.pt")},
        recipe=recipe,
    ), rows
