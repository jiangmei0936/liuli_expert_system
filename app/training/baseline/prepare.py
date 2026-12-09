"""Read/validate/copy baseline inputs; never load a checkpoint or mutate source files."""

from __future__ import annotations

import json
import math
import uuid
from pathlib import Path
from typing import Callable

from PIL import Image

from app.training.baseline.files import immutable_text, sha256, verified_copy
from app.training.storage import encode, timestamp
from contracts.training import LABEL_TO_ID, SOURCE_IDS, summarize, target_fields

# MPO is a multi-picture JPEG; the original training loader uses frame zero.
_SUFFIX = {"JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png", "WEBP": ".webp", "TIFF": ".tiff", "BMP": ".bmp"}


def prepare(
    *, manifest: Path, checkpoint: Path, backbone: Path, summary: Path, data_dir: Path,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict:
    source_hash = sha256(manifest)
    source_summary = json.loads(summary.read_text())
    if source_summary.get("label2id") != LABEL_TO_ID:
        raise ValueError("原训练记录的八档标签顺序不匹配")
    args = source_summary.get("args", {})
    if args.get("head") != "ordinal" or args.get("num_heads") != 3 or args.get("backbone_kind") != "naflex":
        raise ValueError("仅支持已确认的三来源 NAFlex ordinal 基线")
    records = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    if not records:
        raise ValueError("初始清单为空")
    data_dir = data_dir.resolve()
    root = data_dir / "training"
    version_dir, model_dir = root / "versions" / "B0", root / "models" / "baseline-siglip2"
    created = timestamp()
    assets: dict[str, dict] = {}
    samples, annotations, members, canonical, summary_rows = [], [], [], [], []
    seen_refs: set[str] = set()
    for number, row in enumerate(records):
        if row.get("split") not in ("train", "val", "test"):
            raise ValueError(f"第 {number + 1} 条划分无效")
        source = row.get("source_group")
        if source not in SOURCE_IDS or row.get("src_id") != SOURCE_IDS[source]:
            raise ValueError(f"第 {number + 1} 条来源与评分头映射无效")
        if row.get("label_id") != LABEL_TO_ID.get(row.get("label")):
            raise ValueError(f"第 {number + 1} 条标签顺序无效")
        fields = target_fields(
            category=row["category"], label=row["label"],
            soft=row["soft"], weight=row.get("weight", 1.0),
        )
        if not isinstance(row.get("score"), (int, float)) or not math.isfinite(row["score"]):
            raise ValueError("原始 score 不是有限数值")
        source_path = Path(row["image"])
        if not source_path.is_absolute():
            source_path = manifest.parent.parent / source_path
        if not source_path.is_file():
            raise ValueError(f"图片缺失：第 {number + 1} 条")
        if source_path.stat().st_size > 80 * 1024 * 1024:
            raise ValueError("原始图片超过 80 MiB，需要人工检查")
        with Image.open(source_path) as image:
            width, height, format_name = *image.size, image.format
            if width * height > 100_000_000 or min(width, height) < 1:
                raise ValueError("原始图片尺寸超出安全范围")
            image.verify()
        if format_name not in _SUFFIX:
            raise ValueError(f"暂不支持的原始图片格式：{format_name}")
        digest = sha256(source_path)
        relpath = Path("training") / "assets" / digest[:2] / f"{digest}{_SUFFIX[format_name]}"
        if digest not in assets:
            verified_copy(source_path, data_dir / relpath, digest)
            assets[digest] = {
                "sha256": digest, "relpath": str(relpath), "byte_size": source_path.stat().st_size,
                "width": width, "height": height,
                "media_type": "image/jpeg" if format_name == "MPO" else Image.MIME.get(format_name, "application/octet-stream"),
            }
        source_ref = f"{source_hash}:{number}"
        if source_ref in seen_refs:
            raise ValueError("重复的原始清单位置")
        seen_refs.add(source_ref)
        sample_id = uuid.uuid5(uuid.NAMESPACE_URL, f"liuli-training:{source_ref}").hex
        annotation_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{sample_id}:1").hex
        samples.append({
            "id": sample_id, "asset_sha256": digest, "source_ref": source_ref, "origin": "baseline",
            "source_group": source, "raw": row, "initial_split": row["split"],
            "annotation_id": annotation_id, "created_at": created,
        })
        annotations.append({
            **fields, "id": annotation_id, "sample_id": sample_id,
            "category_raw": str(row.get("category_raw", row["category"])), "created_at": created,
        })
        members.append({
            "dataset_id": "B0", "sample_id": sample_id, "annotation_id": annotation_id,
            "split": row["split"], "group_key": digest,
        })
        canonical.append({
            **row, "image": str(relpath), "sample_id": sample_id, "annotation_id": annotation_id,
            "asset_sha256": digest, "label_type": fields["label_type"],
        })
        summary_rows.append({
            **fields, "asset_sha256": digest, "source_group": source, "split": row["split"],
            "approval_status": "baseline", "category_raw": str(row.get("category_raw", row["category"])),
        })
        if progress and (number % 100 == 0 or number + 1 == len(records)):
            progress(number + 1, len(records), "校验并复制原始图片")

    verified_copy(manifest, version_dir / "source.jsonl", source_hash)
    manifest_hash = immutable_text(
        version_dir / "manifest.jsonl", "".join(encode(row) + "\n" for row in canonical),
    )
    checkpoint_hash = verified_copy(checkpoint, model_dir / "best.pt")
    for name in ("config.json", "preprocessor_config.json"):
        verified_copy(backbone / name, model_dir / "backbone" / name)
    verified_copy(summary, model_dir / "original_summary.json")
    metadata = {
        "source_summary": source_summary, "source_manifest_sha256": source_hash,
        "dataset_id": "B0", "output": "eight_band_ordinal", "heads": SOURCE_IDS,
        "deployment_ready": False, "notes": "仅登记基线；尚未执行本平台推理与验收",
    }
    immutable_text(model_dir / "bundle.json", encode(metadata))
    return {
        "assets": list(assets.values()), "samples": samples, "annotations": annotations,
        "members": members,
        "dataset": {
            "id": "B0", "name": "SigLIP2 初始基线 B0",
            "manifest_relpath": str((version_dir / "manifest.jsonl").relative_to(data_dir)),
            "manifest_sha256": manifest_hash, "created_at": created,
            "selection": {"kind": "baseline", "source_manifest_sha256": source_hash, "preserve_original_split": True},
            "summary": summarize(summary_rows),
        },
        "model": {
            "id": "baseline-siglip2", "name": "SigLIP2 初始模型",
            "checkpoint_relpath": str((model_dir / "best.pt").relative_to(data_dir)),
            "checkpoint_sha256": checkpoint_hash, "bundle_relpath": str(model_dir.relative_to(data_dir)),
            "metadata": metadata, "created_at": created,
        },
    }
