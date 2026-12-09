"""Verify a completed worker receipt before registering an immutable model/report."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from contracts.training import BANDS, SOURCE_IDS
from contracts.training_recipe import MODEL_FAMILY, TrainingJobSpec


def inference_version(directory: Path, profile: dict, checkpoint_sha256: str) -> str:
    payload = json.dumps({
        "family": MODEL_FAMILY, "runtime": profile, "checkpoint_sha256": checkpoint_sha256,
        "labels": list(BANDS), "heads": SOURCE_IDS, "processor": "fast", "attention": "sdpa",
    }, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(payload.encode())
    for name in ("config.json", "preprocessor_config.json"):
        digest.update((directory / "backbone" / name).read_bytes())
    return "sha256:" + digest.hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def controlled_path(root: Path, relative: str) -> Path:
    if Path(relative).is_absolute():
        raise ValueError("产物只能使用相对路径")
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve() / "training/runs"):
        raise ValueError("训练产物越界")
    return path


def validate_completed(root: Path, spec: TrainingJobSpec, result: dict) -> dict:
    expected = {
        "state": "succeeded", "job_id": spec.id, "model_key": spec.model_key, "dataset_id": spec.dataset.id,
        "bundle_relpath": spec.output_relpath + "/model",
        "checkpoint_relpath": spec.output_relpath + "/model/best.pt",
        "report_relpath": spec.output_relpath + "/report.json",
    }
    if any(result.get(key) != value for key, value in expected.items()):
        raise ValueError("训练回执与冻结任务不一致")
    for path_key, hash_key in (("checkpoint_relpath", "checkpoint_sha256"), ("report_relpath", "report_sha256")):
        if file_sha256(controlled_path(root, result[path_key])) != result.get(hash_key):
            raise ValueError("训练产物校验失败")
    directory = controlled_path(root, result["bundle_relpath"])
    bundle = json.loads((directory / "bundle.json").read_text())
    report = json.loads(controlled_path(root, result["report_relpath"]).read_text())
    if (
        bundle.get("family") != MODEL_FAMILY or bundle.get("job_id") != spec.id
        or bundle.get("dataset_id") != spec.dataset.id
        or bundle.get("initial_model_id") != spec.initial_model.id
        or report.get("dataset") != spec.dataset.model_dump()
        or report.get("initial_model") != spec.initial_model.model_dump()
        or report.get("recipe") != spec.recipe.model_dump() or report.get("mode") != spec.mode
        or report.get("runtime") != bundle.get("runtime")
        or bool(report.get("synthetic_only")) != bool(bundle.get("synthetic_only"))
        or bool(result.get("synthetic_only")) != bool(bundle.get("synthetic_only"))
    ):
        raise ValueError("模型包或报告来源与任务不一致")
    fingerprint = inference_version(directory, bundle["runtime"], result["checkpoint_sha256"])
    if any(document.get("inference_version") != fingerprint for document in (bundle, report, result)):
        raise ValueError("固定推理策略的模型指纹不一致")
    if bundle.get("deployment_ready") is not (not bundle["synthetic_only"]):
        raise ValueError("模型部署资格与合成标志不一致")
    return {
        "id": spec.model_key, "family": MODEL_FAMILY,
        "checkpoint_relpath": result["checkpoint_relpath"], "checkpoint_sha256": result["checkpoint_sha256"],
        "bundle_relpath": result["bundle_relpath"],
        "metadata": {
            "dataset_id": spec.dataset.id, "job_id": spec.id, "initial_model_id": spec.initial_model.id,
            "report_relpath": result["report_relpath"], "report_sha256": result["report_sha256"],
            "test_cohort_sha256": report["test_cohort_sha256"], "recipe": spec.recipe.model_dump(),
            "synthetic_only": bool(bundle.get("synthetic_only")), "runtime": bundle["runtime"],
            "inference_version": fingerprint,
        },
    }


def read_saved_report(root: Path, spec: TrainingJobSpec, result: dict) -> dict:
    relative = spec.output_relpath + "/report.json"
    if (result.get("state"), result.get("job_id"), result.get("report_relpath")) != ("succeeded", spec.id, relative):
        raise ValueError("任务没有可验证的成功报告")
    path = controlled_path(root, relative)
    if file_sha256(path) != result.get("report_sha256"):
        raise ValueError("保存的报告已变化，拒绝显示未经验证的指标")
    report = json.loads(path.read_text())
    if (report.get("dataset") != spec.dataset.model_dump()
            or report.get("initial_model") != spec.initial_model.model_dump()
            or report.get("recipe") != spec.recipe.model_dump()
            or report.get("mode") != spec.mode):
        raise ValueError("保存的报告不属于当前冻结任务")
    return report
