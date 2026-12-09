"""Lead-authored numerical recipe. Called only after an explicit queued request."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import shutil
import time
from contextlib import nullcontext
from itertools import islice
from importlib.metadata import version
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader

from contracts.training import LABEL_TO_ID, evaluation_report
from contracts.training_recipe import MODEL_FAMILY, POLICIES, TrainingJobSpec
from contracts.training_artifacts import inference_version
from services.art_model.model import (
    canonical, configure_trainable, confined, load_bundle, policy_logits, sha256, weighted_ordinal_loss,
)
from services.trainer.data import (
    ArtworkDataset, choose_policy, cohort_hash, collate, predictions, read_manifest, truth_types,
)


class RunCancelled(RuntimeError):
    pass


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(canonical(value) + "\n")
    os.replace(temporary, path)


def atomic_torch(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    torch.save(value, temporary)
    os.replace(temporary, path)


def learning_rate_factor(completed_updates: int, total_updates: int, warmup_updates: int) -> float:
    if completed_updates < warmup_updates:
        return (completed_updates + 1) / warmup_updates
    progress = (completed_updates - warmup_updates) / max(1, total_updates - warmup_updates)
    return max(0.0, (1 + math.cos(math.pi * min(1.0, progress))) / 2)


def run_job(spec: TrainingJobSpec, root: Path):
    recipe = spec.recipe
    root = root.resolve()
    output = confined(root, spec.output_relpath, ("training/runs",))
    output.mkdir(parents=True, exist_ok=True)
    if (output / "result.json").exists() or (output / "events.jsonl").exists():
        raise ValueError("任务已执行过；重新尝试必须创建新任务，不能覆盖历史现场")
    atomic_json(output / "request.json", spec.model_dump())
    started = time.monotonic()

    def cancelled():
        if (output / "cancel.requested").exists():
            raise RunCancelled("管理员已请求取消")

    def event(value):
        with (output / "events.jsonl").open("a") as handle:
            handle.write(canonical(value) + "\n")
        atomic_json(output / "progress.json", value)

    try:
        cancelled()
        torch.set_num_threads(recipe.cpu_threads)
        random.seed(recipe.seed)
        np.random.seed(recipe.seed)
        torch.manual_seed(recipe.seed)
        if recipe.device == "cuda":
            if not torch.cuda.is_available():
                raise ValueError("CUDA 不可用，不自动回退到 CPU")
            torch.cuda.manual_seed_all(recipe.seed)
            if recipe.precision == "bfloat16" and torch.cuda.get_device_capability()[0] < 8:
                raise ValueError("当前 GPU 不支持本配方的 bfloat16")
        splits = read_manifest(root, spec.dataset, allow_unclassified=spec.mode == "evaluate")
        if not splits["val"] or not splits["test"] or (spec.mode == "train" and not splits["train"]):
            raise ValueError("训练须含 train/val/test；仅评估也须含 val/test，不在测试集选择策略")
        cancelled()
        initial = confined(root, spec.initial_model.bundle_relpath, ("training/models", "training/runs"))
        model, processor, profile, parent_bundle, _ = load_bundle(initial, spec.initial_model.checkpoint_sha256)
        synthetic = bool(parent_bundle.get("synthetic_only"))
        if synthetic and os.environ.get("TRAINER_ALLOW_SYNTHETIC") != "1":
            raise ValueError("合成模型仅可用于显式隔离测试")
        profile = dict(profile)
        if spec.mode == "train":
            profile.update({key: getattr(recipe, key) for key in
                            ("grid", "overlap", "global_patches", "tile_patches", "head_dropout")})
            for head in model.heads:
                head[1].p, head[4].p = recipe.head_dropout, recipe.head_dropout * 2 / 3
        model.to(recipe.device)
        generator = torch.Generator().manual_seed(recipe.seed)
        loaders = {
            split: DataLoader(
                ArtworkDataset(rows, processor, profile, split == "train" and recipe.augmentation == "art"),
                batch_size=recipe.batch_size if split == "train" else recipe.eval_batch_size,
                shuffle=split == "train", num_workers=recipe.num_workers, collate_fn=collate,
                generator=generator if split == "train" else None, drop_last=False,
            ) for split, rows in splits.items() if rows
        }

        def context():
            return torch.autocast("cuda", dtype=torch.bfloat16) if recipe.precision == "bfloat16" else nullcontext()

        @torch.inference_mode()
        def evaluate(split):
            model.eval()
            values, labels = [], []
            for batch in loaders[split]:
                cancelled()
                # Training may use bf16; model selection and saved reports use the
                # same float32 inference contract as the standalone candidate scorer.
                values.append(model(**{key: tensor.to(recipe.device) for key, tensor in batch["inputs"].items()}).float().cpu())
                labels.append(batch["labels"])
            return torch.cat(values), torch.cat(labels)

        destination = output / "model"
        destination.mkdir()
        best_path = destination / "best.pt"

        def save_best():
            atomic_torch(best_path, {
                "model": {key: value.detach().cpu() for key, value in model.state_dict().items()},
                "label2id": LABEL_TO_ID, "head": "ordinal", "backbone_kind": "naflex",
            })

        curves, best_key, best_epoch, selected_policy = [], None, 0, None
        if spec.mode == "train":
            configure_trainable(model, recipe.trainable_layers)
            optimizer = torch.optim.AdamW(
                [parameter for parameter in model.parameters() if parameter.requires_grad],
                lr=recipe.learning_rate, weight_decay=recipe.weight_decay,
            )
            total_updates = recipe.epochs * math.ceil(len(loaders["train"]) / recipe.accumulation_steps)
            scheduler = torch.optim.lr_scheduler.LambdaLR(
                optimizer, lambda step: learning_rate_factor(step, total_updates, math.ceil(total_updates * recipe.warmup_ratio)),
            )
            no_improvement = 0
            for epoch in range(1, recipe.epochs + 1):
                model.train()
                if recipe.trainable_layers == 0:
                    model.vision_tower.eval()
                iterator, epoch_loss, count = iter(loaders["train"]), 0.0, 0
                while window := list(islice(iterator, recipe.accumulation_steps)):
                    cancelled()
                    window_size = sum(len(batch["labels"]) for batch in window)
                    used_sources = set()
                    optimizer.zero_grad(set_to_none=True)
                    for batch in window:
                        size = len(batch["labels"])
                        used_sources.update(batch["sources"].tolist())
                        with context():
                            logits = model(**{key: tensor.to(recipe.device) for key, tensor in batch["inputs"].items()})
                            indices = batch["sources"].to(recipe.device)
                            routed = logits[torch.arange(size, device=recipe.device), indices]
                            loss = weighted_ordinal_loss(
                                routed, batch["soft"].to(recipe.device), batch["weights"].to(recipe.device),
                            )
                        if not bool(torch.isfinite(loss)):
                            raise ValueError("训练损失不是有限值")
                        (loss * size / window_size).backward()
                        epoch_loss += float(loss.detach()) * size
                        count += size
                    # Gathering a source head creates zero grads for other heads.
                    # AdamW would still decay them; untouched sources must stay untouched.
                    for source_id, head in enumerate(model.heads):
                        if source_id not in used_sources:
                            for parameter in head.parameters():
                                parameter.grad = None
                    torch.nn.utils.clip_grad_norm_(model.parameters(), recipe.max_grad_norm, error_if_nonfinite=True)
                    optimizer.step()
                    scheduler.step()
                validation_logits, labels = evaluate("val")
                policy, key = choose_policy(validation_logits, labels, recipe.head_policy)
                improved = best_key is None or key > best_key
                if improved:
                    best_key, best_epoch, selected_policy, no_improvement = key, epoch, policy, 0
                    save_best()
                else:
                    no_improvement += 1
                point = {
                    "stage": "epoch", "epoch": epoch, "train_loss": epoch_loss / count,
                    "validation_correct": key[0], "validation_pm1_correct": key[1], "validation_n": len(labels),
                    "policy": policy, "is_best": improved, "elapsed_seconds": time.monotonic() - started,
                }
                curves.append(point)
                event(point)
                atomic_torch(output / "last_state.pt", {
                    "model": model.state_dict(), "optimizer": optimizer.state_dict(), "scheduler": scheduler.state_dict(),
                    "epoch": epoch, "recipe": recipe.model_dump(), "dataset_sha256": spec.dataset.manifest_sha256,
                    "python_rng": random.getstate(), "torch_rng": torch.get_rng_state(),
                    "cuda_rng": torch.cuda.get_rng_state_all() if recipe.device == "cuda" else [],
                    "numpy_rng": {"kind": np.random.get_state()[0], "keys": np.random.get_state()[1].tolist(),
                                  "position": np.random.get_state()[2], "has_gauss": np.random.get_state()[3],
                                  "cached_gaussian": np.random.get_state()[4]},
                })
                if recipe.patience and no_improvement >= recipe.patience:
                    break
            model.load_state_dict(torch.load(best_path, map_location=recipe.device, weights_only=True)["model"], strict=True)
        else:
            validation_logits, labels = evaluate("val")
            selected_policy, best_key = choose_policy(validation_logits, labels, recipe.head_policy)
            save_best()
        cancelled()
        profile["head_policy"] = selected_policy
        validation_logits, _ = evaluate("val")
        test_logits, _ = evaluate("test")  # Policy is frozen BEFORE inspecting this cohort.
        test_routed = test_logits[torch.arange(len(splits["test"])), torch.tensor([row["src_id"] for row in splits["test"]])]
        report = {
            "schema_version": 1, "mode": spec.mode, "recipe": recipe.model_dump(),
            "dataset": spec.dataset.model_dump(), "initial_model": spec.initial_model.model_dump(),
            "test_cohort_sha256": cohort_hash(splits["test"]), "best_epoch": best_epoch,
            "selection": {"scope": "validation_only", "criterion": "exact_count_then_pm1_count",
                          "tie_order": list(POLICIES), "policy": selected_policy,
                          "policy_source": "validation_selected"
                          if recipe.head_policy == "select_on_validation" else "administrator_fixed"},
            "runtime": profile, "curves": curves, "synthetic_only": synthetic,
            "test_truth_types": truth_types(splits["test"]),
            "environment": {
                "python": platform.python_version(), "torch": str(torch.__version__),
                "transformers": version("transformers"), "numpy": np.__version__,
                "device": recipe.device, "training_precision": recipe.precision,
                "evaluation_precision": "float32",
                "float32_matmul_precision": torch.get_float32_matmul_precision(),
                "deterministic_algorithms": torch.are_deterministic_algorithms_enabled(),
            },
            "validation": evaluation_report(splits["val"], predictions(splits["val"], policy_logits(validation_logits, selected_policy))),
            "test": evaluation_report(splits["test"], predictions(splits["test"], policy_logits(test_logits, selected_policy))),
            "diagnostic_source_routed_test": evaluation_report(splits["test"], predictions(splits["test"], test_routed)),
            "diagnostic_note": "按真实来源选头仅为研究诊断，不能冒充固定头线上成绩。",
        }
        backbone = destination / "backbone"
        backbone.mkdir()
        for name in ("config.json", "preprocessor_config.json"):
            shutil.copyfile(initial / "backbone" / name, backbone / name)
        checkpoint_digest = sha256(best_path)
        fingerprint = inference_version(destination, profile, checkpoint_digest)
        report["inference_version"] = fingerprint
        bundle = {
            "family": MODEL_FAMILY, "runtime": profile, "dataset_id": spec.dataset.id,
            "job_id": spec.id, "initial_model_id": spec.initial_model.id,
            "synthetic_only": synthetic, "deployment_ready": not synthetic,
            "inference_version": fingerprint,
        }
        atomic_json(destination / "bundle.json", bundle)
        atomic_json(output / "report.json", report)
        result = {
            "state": "succeeded", "job_id": spec.id, "model_key": spec.model_key,
            "bundle_relpath": destination.relative_to(root).as_posix(),
            "checkpoint_relpath": best_path.relative_to(root).as_posix(), "checkpoint_sha256": checkpoint_digest,
            "report_relpath": (output / "report.json").relative_to(root).as_posix(),
            "report_sha256": sha256(output / "report.json"), "synthetic_only": synthetic,
            "dataset_id": spec.dataset.id, "elapsed_seconds": time.monotonic() - started,
            "inference_version": fingerprint,
        }
        atomic_json(output / "result.json", result)
        event({"stage": "complete", **result})
        return result
    except Exception as exc:
        result = {"state": "cancelled" if isinstance(exc, RunCancelled) else "failed",
                  "job_id": spec.id, "error": f"{type(exc).__name__}: {exc}"[:1000]}
        atomic_json(output / "result.json", result)
        event(result)
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    spec = TrainingJobSpec.model_validate_json(args.request.read_text())
    run_job(spec, args.data_dir)


if __name__ == "__main__":
    main()
