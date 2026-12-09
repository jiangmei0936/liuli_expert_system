"""Capture a tiny synthetic baseline once, exclusively below the private QA area."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import torch

from contracts.training import summarize
from contracts.training_recipe import MODEL_FAMILY
from services.art_model.model import canonical
from tests.fixtures.trainer import tiny_fixture


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    root = args.data_dir.resolve()
    anchor = Path("/tmp/training_implementation").resolve()
    if root == anchor or not root.is_relative_to(anchor):
        raise ValueError("合成 QA 数据只能创建于 /tmp/training_implementation 的独立子目录")
    capture = root / "qa_seed.json"
    marker = root / ".liuli-synthetic-only"
    if capture.exists():
        saved = json.loads(capture.read_text())
        if not marker.is_file() or saved.get("synthetic_only") is not True:
            raise ValueError("已有目录不是本工具创建的合成 QA 基线")
        print(f"Reusing frozen synthetic inputs: {capture}")
        return
    if root.exists() and any(root.iterdir()):
        raise ValueError("拒绝覆盖非空数据目录；先选择全新 QA 数据根")
    root.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(42)
    spec, rows = tiny_fixture(root, mode="train")
    captured = {
        "schema_version": 1, "synthetic_only": True,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "dataset": spec.dataset.model_dump(),
        "initial_model": {
            **spec.initial_model.model_dump(), "family": MODEL_FAMILY,
            "synthetic_only": True,
            "checkpoint_relpath": spec.initial_model.bundle_relpath + "/best.pt",
        },
        "recipe": spec.recipe.model_dump(), "rows": rows, "summary": summarize(rows),
        "notice": "12 张人工合成图片和随机小模型；所有指标仅验证流程，不代表真实模型效果。",
    }
    capture.write_text(canonical(captured) + "\n")
    marker.write_text("synthetic-only; never eligible for publication\n")
    print(f"Captured synthetic inputs without running training: {capture}")


if __name__ == "__main__":
    main()
