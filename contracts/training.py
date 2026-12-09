"""Portable eight-band targets; no platform, model or filesystem imports."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any, Iterable

BANDS = ("90-100", "85-89", "80-84", "75-79", "70-74", "65-69", "60-64", "0-59")
LABEL_TO_ID = {label: index for index, label in enumerate(BANDS)}
SOURCE_IDS = {"yuanlun": 0, "dir_other": 1, "expert": 2}
SOURCE_NAMES = {
    "yuanlun": "远伦教育",
    "expert": "专家来源",
    "dir_other": "其他目录分档",
}
CATEGORIES = ("素描头像", "素描静物", "色彩静物", "色彩风景", "单人速写", "场景速写")
UNCLASSIFIED = "未分类"


def band_for_score(score: float) -> str:
    if isinstance(score, bool) or not math.isfinite(score) or not 0 <= score <= 100:
        raise ValueError("分数必须是 0-100 之间的有限数值")
    for lower, label in zip((90, 85, 80, 75, 70, 65, 60), BANDS):
        if score >= lower:
            return label
    return "0-59"


def probability_vector(values: Iterable[float]) -> list[float]:
    result = list(values)
    if len(result) != 8 or any(
        isinstance(v, bool) or not isinstance(v, (int, float))
        or not math.isfinite(v) or v < 0
        for v in result
    ):
        raise ValueError("软标签必须为八维非负有限数值")
    if abs(sum(result) - 1.0) > 1e-5:
        raise ValueError("软标签概率之和必须为 1")
    return [float(v) for v in result]


def one_hot(label: str) -> list[float]:
    if label not in LABEL_TO_ID:
        raise ValueError("不支持的八档标签")
    return [float(index == LABEL_TO_ID[label]) for index in range(8)]


def strict_five_point(row: dict[str, Any]) -> bool:
    """Match the frozen historical report, including original wide-band exclusion."""
    if row.get("label") not in BANDS[1:7]:
        return False
    match = re.fullmatch(r"\s*(\d+)\s*[-~]\s*(\d+)\s*", str(row.get("score_band_raw", "")))
    return not (match and int(match[2]) - int(match[1]) >= 9)


def target_fields(
    *, category: str, label: str, point_score: float | None = None,
    soft: Iterable[float] | None = None, weight: float = 1.0,
) -> dict[str, Any]:
    if category not in (*CATEGORIES, UNCLASSIFIED):
        raise ValueError("类别必须来自 SigLIP 数据字典")
    if label not in LABEL_TO_ID:
        raise ValueError("不支持的八档标签")
    if isinstance(weight, bool) or not math.isfinite(weight) or not 0 < weight <= 10:
        raise ValueError("样本权重必须大于 0 且不超过 10")
    if point_score is not None and band_for_score(point_score) != label:
        raise ValueError("真实点分必须落在所选八档内")
    return {
        "category": category, "label": label, "label_id": LABEL_TO_ID[label],
        "point_score": point_score,
        "soft": probability_vector(soft) if soft is not None else one_hot(label),
        "weight": float(weight),
        "label_type": "POINT" if point_score is not None else ("SOFT" if soft is not None else "BAND"),
        "quality_status": "unclassified" if category == UNCLASSIFIED else "valid",
    }


def summarize(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Count records once; never mistake known category labels for model sources."""
    counters = {
        key: Counter() for key in ("category", "category_raw", "label", "source_group", "split", "quality_status")
    }
    matrix: dict[str, Counter] = {}
    total = eligible = 0
    assets: set[str] = set()
    for row in rows:
        total += 1
        for key, counter in counters.items():
            counter[str(row.get(key) or "未知")] += 1
        matrix.setdefault(str(row.get("category") or UNCLASSIFIED), Counter())[str(row["label"])] += 1
        if row.get("asset_sha256"):
            assets.add(row["asset_sha256"])
        eligible += int(
            row.get("quality_status") == "valid"
            and row.get("approval_status") in ("baseline", "approved")
        )
    return {
        "total": total, "unique_images": len(assets), "eligible": eligible,
        **{key: dict(value) for key, value in counters.items()},
        "category_bands": {key: dict(value) for key, value in matrix.items()},
    }


def evaluation_report(
    rows: Iterable[dict[str, Any]], predictions: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Evaluate a complete frozen cohort; duplicate/missing predictions are errors."""
    truth = list(rows)
    predicted: dict[str, str] = {}
    for record in predictions:
        key, label = record["sample_id"], record["prediction"]
        if key in predicted or label not in LABEL_TO_ID:
            raise ValueError("预测重复或包含未知分档")
        predicted[key] = label
    keys = [row["sample_id"] for row in truth]
    if len(set(keys)) != len(keys) or set(keys) != set(predicted):
        raise ValueError("评估不完整：样本必须与预测一一对应")
    if any(row["label"] not in LABEL_TO_ID or row["source_group"] not in SOURCE_IDS for row in truth):
        raise ValueError("测试真值包含未知分档或来源")

    def cohort(selected: list[dict[str, Any]]) -> dict[str, Any]:
        def measure(part: list[dict[str, Any]]) -> dict[str, Any]:
            n = len(part)
            exact = sum(predicted[r["sample_id"]] == r["label"] for r in part)
            adjacent = sum(
                abs(LABEL_TO_ID[predicted[r["sample_id"]]] - LABEL_TO_ID[r["label"]]) <= 1
                for r in part
            )
            return {
                "n": n, "correct": exact, "accuracy": exact / n if n else None,
                "pm1_correct": adjacent, "accuracy_pm1": adjacent / n if n else None,
            }
        return {
            name: {
                "total": measure(part),
                "by_band": {band: measure([r for r in part if r["label"] == band]) for band in reversed(BANDS)},
            }
            for name, part in [
                *((source, [r for r in selected if r["source_group"] == source]) for source in SOURCE_NAMES),
                ("mixed", selected),
            ]
        }

    return {
        "schema_version": 1,
        "full_eight_band": cohort(truth),
        "strict_five_point": cohort([row for row in truth if strict_five_point(row)]),
        "label_order": list(BANDS),
        "pm1_definition": "八档有序位置距离 <= 1，包含完全命中",
    }
