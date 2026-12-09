"""Explicit B0 read-only inference migration check, NOT an accuracy evaluation."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

os.environ["CUDA_VISIBLE_DEVICES"] = ""
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np
import torch
from PIL import Image
from transformers import AutoConfig, AutoImageProcessor, Siglip2VisionModel

from contracts.training import BANDS
from services.art_model.model import collate_images, load_bundle, ordinal_ids, prepare_image

CHECKPOINT_SHA256 = "20705ee62473ef34fdc9a74040c301b0f1562c8200ceba873018643859e245db"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--original-code", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    torch.set_num_threads(2)
    sys.path.insert(0, str(args.original_code))
    source_spec = importlib.util.spec_from_file_location(
        "original_siglip2_multisrc", args.original_code / "run_siglip2_multisrc.py",
    )
    reference = importlib.util.module_from_spec(source_spec)
    source_spec.loader.exec_module(reference)
    migrated, processor, profile, _, digest = load_bundle(args.bundle, CHECKPOINT_SHA256)
    migrated.eval()
    source_processor = AutoImageProcessor.from_pretrained(str(args.bundle / "backbone"), local_files_only=True)
    config = AutoConfig.from_pretrained(str(args.bundle / "backbone"), local_files_only=True)
    vision = Siglip2VisionModel(config.vision_config)
    original = reference.MultiScaleSiglip2(
        vision, "naflex", config.vision_config.hidden_size, "attn", profile["grid"], 8,
        "ordinal", profile["head_hidden"], profile["head_dropout"], num_heads=3,
    )
    state = torch.load(args.bundle / "best.pt", map_location="cpu", weights_only=True)
    original.load_state_dict(state["model"], strict=True)
    del state
    original.eval()
    y, x = np.mgrid[:127, :193]
    pixels = np.stack(((x * 3 + y) % 256, (y * 5) % 256, (x + 7 * y) % 256), axis=-1).astype(np.uint8)
    image = Image.fromarray(pixels, "RGB")
    checks = []
    with tempfile.TemporaryDirectory(prefix="liuli-b0-parity-") as temporary:
        path = Path(temporary) / "synthetic.png"
        image.save(path)
        for augment in (False, True):
            dataset = reference.MultiScaleDataset(
                [{"image": str(path), "label_id": 0}], processor=source_processor,
                kind="naflex", grid=profile["grid"], overlap=profile["overlap"],
                tile_grid="fixed", tf_global=None, tf_tile=None,
                max_patches_global=profile["global_patches"], max_patches_tile=profile["tile_patches"],
                train=augment,
            )
            torch.manual_seed(123)
            old_item = dataset[0]
            torch.manual_seed(123)
            new_item = prepare_image(image, processor, profile, augment=augment)
            old_batch = reference.make_collate("naflex")([old_item])
            new_batch = collate_images([new_item])
            for key, value in new_batch.items():
                if not torch.equal(value, old_batch[key]):
                    raise AssertionError(f"Preprocessing mismatch: augmentation={augment}, key={key}")
            checks.append({"augmentation": augment, "preprocessing": "bitwise_equal"})
            if not augment:
                with torch.inference_mode():
                    old_logits = original(**{
                        key: value for key, value in old_batch.items() if key.startswith(("global_", "tile_"))
                    })["logits"]
                    new_logits = migrated(**new_batch)
                torch.testing.assert_close(new_logits, old_logits, atol=1e-6, rtol=1e-6)
                if not torch.equal(ordinal_ids(new_logits), ordinal_ids(old_logits)):
                    raise AssertionError("Ordinal bands differ")
                checks[-1].update({
                    "max_absolute_logit_difference": float((new_logits - old_logits).abs().max()),
                    "all_head_band_ids": ordinal_ids(new_logits).tolist(),
                })
    report = {
        "purpose": "synthetic-input migration parity, not artwork accuracy",
        "checkpoint_sha256": digest, "label_order": list(BANDS), "checks": checks,
        "original_processor": type(source_processor).__name__,
        "migrated_processor": type(processor).__name__,
        "original_attention": original.vision_tower.config._attn_implementation,
        "migrated_attention": migrated.vision_tower.config._attn_implementation,
        "torch_version": torch.__version__, "passed": True,
    }
    args.report.write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
