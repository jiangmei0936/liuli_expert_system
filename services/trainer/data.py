"""Frozen, hash-verified training inputs; no live review/database reads."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import torch
from PIL import Image
from torch.utils.data import Dataset

try:
    import pillow_heif
except ImportError:
    pillow_heif = None

from contracts.training import BANDS, CATEGORIES, LABEL_TO_ID, SOURCE_IDS, UNCLASSIFIED, target_fields
from contracts.training_recipe import POLICIES
from services.art_model.model import canonical, collate_images, confined, ordinal_ids, policy_logits, prepare_image, sha256

if pillow_heif is not None:
    pillow_heif.register_heif_opener()


def read_manifest(root: Path, descriptor, *, allow_unclassified=False) -> dict[str, list[dict]]:
    manifest = confined(root, descriptor.manifest_relpath, ("training/versions",))
    if sha256(manifest) != descriptor.manifest_sha256:
        raise ValueError("冻结清单校验失败")
    if manifest.stat().st_size > 200 * 1024 * 1024:
        raise ValueError("冻结清单超过安全大小")
    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    if not 1 <= len(rows) <= 100_000:
        raise ValueError("数据版本样本数无效")
    samples, images, groups = set(), set(), {}
    result = {"train": [], "val": [], "test": []}
    for original in rows:
        row = dict(original)
        if row["sample_id"] in samples or row["asset_sha256"] in images:
            raise ValueError("冻结版本含重复样本或同图多份标注")
        samples.add(row["sample_id"])
        images.add(row["asset_sha256"])
        if row["category"] not in (*CATEGORIES, UNCLASSIFIED) or row["label"] not in BANDS:
            raise ValueError("类别或八档标签无效")
        if row["category"] == UNCLASSIFIED and not allow_unclassified:
            raise ValueError("未分类样本只允许保留于历史数据评估，不可用于新训练")
        if isinstance(row["label_id"], bool) or row["label_id"] != LABEL_TO_ID[row["label"]]:
            raise ValueError("八档标签 ID 不匹配")
        if row["source_group"] not in SOURCE_IDS or isinstance(row["src_id"], bool) or row["src_id"] != SOURCE_IDS[row["source_group"]]:
            raise ValueError("来源口径 ID 不匹配")
        target_fields(category=row["category"], label=row["label"], point_score=row.get("point_score"),
                      soft=row["soft"], weight=row["weight"])
        split = row["split"]
        if split not in result:
            raise ValueError("未知数据划分")
        group = row["group_key"]
        if group in groups and groups[group] != split:
            raise ValueError("同一作品组跨集合泄漏")
        groups[group] = split
        image = confined(root, row["image"], ("training/assets",))
        if image.stat().st_size > 80 * 1024 * 1024 or sha256(image) != row["asset_sha256"]:
            raise ValueError("图片文件过大或内容校验失败")
        row["_image"] = str(image)
        result[split].append(row)
    return result


def cohort_hash(rows: list[dict]) -> str:
    records = [{key: value for key, value in row.items() if key not in ("_image", "image")}
               for row in sorted(rows, key=lambda item: item["sample_id"])]
    return hashlib.sha256(canonical(records).encode()).hexdigest()


class ArtworkDataset(Dataset):
    def __init__(self, rows, processor, profile, augment=False):
        self.rows, self.processor, self.profile, self.augment = rows, processor, profile, augment

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows[index]
        with Image.open(row["_image"]) as source:
            if source.width * source.height > 100_000_000:
                raise ValueError("图片像素超过安全上限")
            image = source.convert("RGB")  # Original recipe: frame 0, without EXIF rotation.
        try:
            item = prepare_image(image, self.processor, self.profile, self.augment)
        finally:
            image.close()
        return {**item, "label": row["label_id"], "soft": row["soft"], "weight": row["weight"], "src_id": row["src_id"]}


def collate(batch):
    return {
        "inputs": collate_images(batch),
        "labels": torch.tensor([row["label"] for row in batch], dtype=torch.long),
        "soft": torch.tensor([row["soft"] for row in batch], dtype=torch.float32),
        "weights": torch.tensor([row["weight"] for row in batch], dtype=torch.float32),
        "sources": torch.tensor([row["src_id"] for row in batch], dtype=torch.long),
    }


def choose_policy(all_logits, labels, requested):
    choices = POLICIES if requested == "select_on_validation" else (requested,)
    best = None
    for policy in choices:
        predicted = ordinal_ids(policy_logits(all_logits, policy))
        key = (int((predicted == labels).sum()), int(((predicted - labels).abs() <= 1).sum()))
        if best is None or key > best[0]:
            best = key, policy
    return best[1], best[0]  # Strict > keeps the declared expert-first tie priority.


def predictions(rows, logits):
    ids = ordinal_ids(logits).tolist()
    if len(rows) != len(ids):
        raise ValueError("评估输出不完整")
    return [{"sample_id": row["sample_id"], "prediction": BANDS[index]} for row, index in zip(rows, ids)]


def truth_types(rows):
    return dict(Counter(row.get("label_type", "unknown") for row in rows))
