"""Reproducible, group-safe split assignment for new frozen datasets."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from fractions import Fraction

SPLIT_ALGORITHM = "sha256_stratified_group_v1"


def assign_splits(
    rows: list[dict], *, mode: str = "preserve", ratios: tuple = (0.8, 0.1, 0.1),
    seed: int = 42, protect_b0_test: bool = True, overrides: dict | None = None,
) -> dict[str, str]:
    if mode not in ("preserve", "stratified_hash"):
        raise ValueError("不支持的数据划分方式")
    if len(ratios) != 3 or any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not 0 <= x <= 1
        for x in ratios
    ) or abs(sum(ratios) - 1) > 1e-9:
        raise ValueError("train/val/test 目标比例必须在 0-1 之间且总和为 1")
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**32:
        raise ValueError("随机种子必须是 0-4294967295 的整数")
    overrides = overrides or {}
    fractions = [Fraction(str(value)) for value in ratios]
    total_ratio = sum(fractions)
    train_boundary = int(fractions[0] / total_ratio * 2**256)
    val_boundary = int((fractions[0] + fractions[1]) / total_ratio * 2**256)
    if set(overrides) - {row["id"] for row in rows}:
        raise ValueError("手工划分包含未选中的样本")
    groups: dict[str, list[dict]] = defaultdict(list)
    assets: set[str] = set()
    for row in rows:
        if row["asset_sha256"] in assets:
            raise ValueError("同一图片选中了多份标注，请只保留一份最终标注")
        assets.add(row["asset_sha256"])
        groups[row.get("group_key") or row["asset_sha256"]].append(row)
    output = {}
    for key, members in sorted(groups.items()):
        manual = {overrides[r["id"]] for r in members if r["id"] in overrides}
        if len(manual) > 1 or not manual.issubset({"train", "val", "test"}):
            raise ValueError("同一作品组不能被手工分到不同集合")
        locked = protect_b0_test and any(row.get("b0_split") == "test" for row in members)
        if locked and manual and manual != {"test"}:
            raise ValueError("B0 测试作品受保护；移动前须明确允许重新划分历史测试集")
        if locked:
            chosen = "test"
        elif manual:
            chosen = next(iter(manual))
        else:
            old = {
                row.get("b0_split") or row.get("initial_split") for row in members
                if row.get("b0_split") or row.get("origin") == "baseline"
            }
            old.discard(None)
            if mode == "preserve" and len(old) > 1:
                raise ValueError("同一作品组的原划分冲突，需重新按组划分")
            if mode == "preserve" and old:
                chosen = next(iter(old))
            else:
                stratum = sorted({(r["category"], r["label"], r["source_group"]) for r in members})
                digest = hashlib.sha256(f"{seed}|{stratum!r}|{key}".encode()).digest()
                draw = int.from_bytes(digest, "big")
                chosen = "train" if draw < train_boundary else ("val" if draw < val_boundary else "test")
        output.update({row["id"]: chosen for row in members})
    return output
