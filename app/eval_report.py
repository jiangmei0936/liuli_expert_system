"""评画总结：按日把专家审判汇总成总表和每日明细。

口径（一张图只计最新一条审判）：
- 有效作品 = 已评分且专家给过分档判定、双方分档能对上该预测快照的分档体系
- 分档准确 = 专家认同 AI 分档，或改正后仍落在同一档
- 高 N 档 = AI 比专家高 N 档；低 N 档同理
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.config import LEGACY_REVIEW_BANDS, REVIEW_SCORE_BANDS
from app.db import all_score_reviews, list_score_items
from app.stats import _rate
from app.scoring.bands import LEGACY_SCHEMA, review_bands

# 分档从高到低。AI 下标更小 = 给分更高。
_BAND_INDEX = {label: idx for idx, label in enumerate(REVIEW_SCORE_BANDS)}
# 合并前落库的细分标签折算到「50以下」，历史审判继续参与准确率统计
for _legacy, _merged in LEGACY_REVIEW_BANDS.items():
    _BAND_INDEX.setdefault(_legacy, _BAND_INDEX[_merged])

_DEVIATION_ROWS = (
    ("accurate", "分档准确"),
    ("high1", "AI 高出 1 档"),
    ("low1", "AI 低出 1 档"),
    ("high2", "AI 高出 2 档"),
    ("low2", "AI 低出 2 档"),
    ("high3", "AI 高出 3 档及以上"),
    ("low3", "AI 低出 3 档及以上"),
)


def _date_label(date: str) -> str:
    try:
        parsed = datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        return date
    return f"{parsed.month}月{parsed.day}日"


def category_name(art_type_cn: str, detail_type: str) -> str:
    kind = (art_type_cn or "").strip()
    detail = (detail_type or "").strip()
    kind_key = "速写" if kind.startswith("速写") else kind
    mapping = {
        ("素描", "真人头像"): "素描头像",
        ("素描", "头像"): "素描头像",
        ("素描", "静物"): "素描静物",
        ("素描", "石膏头像"): "素描头像",
        ("色彩", "静物"): "色彩静物",
        ("色彩", "风景"): "色彩风景",
        ("色彩", "头像"): "色彩头像",
        ("速写", "单人"): "单人速写",
        ("速写", "双人"): "双人速写",
        ("速写", "多人"): "多人速写",
        ("速写", "场景"): "场景速写",
    }
    return mapping.get((kind_key, detail)) or mapping.get((kind, detail)) or (
        f"{kind}{detail}".strip() or "未分类"
    )


def band_delta(ai_label: str, human_label: str, *, schema: str = LEGACY_SCHEMA) -> Optional[int]:
    """正数 = AI 比人工高几档，负数 = 低几档。"""
    indices = _BAND_INDEX if schema in ("", LEGACY_SCHEMA) else {
        label: index for index, label in enumerate(review_bands(schema))
    }
    ai_idx = indices.get((ai_label or "").strip())
    human_idx = indices.get((human_label or "").strip())
    if ai_idx is None or human_idx is None:
        return None
    return human_idx - ai_idx


def delta_key(delta: int) -> str:
    if delta == 0:
        return "accurate"
    if delta == 1:
        return "high1"
    if delta == -1:
        return "low1"
    if delta == 2:
        return "high2"
    if delta == -2:
        return "low2"
    if delta >= 3:
        return "high3"
    return "low3"


def _empty_buckets() -> Dict[str, int]:
    return {key: 0 for key, _ in _DEVIATION_ROWS}


def _human_band(review: Dict[str, Any]) -> str:
    if review.get("score_verdict") == "disagree":
        return (review.get("score_label_fixed") or "").strip()
    return (review.get("ai_score_label") or "").strip()


def _latest_review_by_item() -> Dict[str, Dict[str, Any]]:
    latest: Dict[str, Dict[str, Any]] = {}
    for review in all_score_reviews():
        item_id = review.get("item_id")
        if not item_id:
            continue
        previous = latest.get(item_id)
        if previous is None or str(review.get("updated_at") or "") >= str(
            previous.get("updated_at") or ""
        ):
            latest[item_id] = review
    return latest


def _collect_rows() -> Dict[str, List[Dict[str, Any]]]:
    reviews = _latest_review_by_item()
    grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in list_score_items():
        if item.get("status") != "ready":
            continue
        review = reviews.get(item["id"])
        if not review:
            continue
        ai_label = (review.get("ai_score_label") or item.get("ai_score_label") or "").strip()
        human_label = _human_band(review)
        delta = band_delta(ai_label, human_label, schema=review.get("ai_score_band_schema") or LEGACY_SCHEMA)
        if delta is None:
            continue
        date = item.get("batch_date") or str(item.get("created_at") or "")[:10]
        if not date:
            continue
        grouped[date].append(
            {
                "category": category_name(
                    str(item.get("art_type_cn") or ""), str(item.get("detail_type") or "")
                ),
                "key": delta_key(delta),
            }
        )
    return grouped


def _conclusion(by_category: List[Dict[str, Any]]) -> str:
    ranked = [row for row in by_category if row.get("count")]
    if not ranked:
        return ""
    ranked.sort(key=lambda item: (-item["accuracy"], item["name"]))
    if len(ranked) == 1:
        only = ranked[0]
        return f"{only['name']}准确率 {only['accuracy'] * 100:.0f}%（当天仅此一类）。"
    best, worst = ranked[0], ranked[-1]
    extra = ""
    if len(ranked) > 2:
        extra = f"，{ranked[1]['name']}次之（{ranked[1]['accuracy'] * 100:.0f}%）"
    return (
        f"{best['name']}准确率最高（{best['accuracy'] * 100:.0f}%）"
        f"{extra}，{worst['name']}准确率最低（{worst['accuracy'] * 100:.0f}%）。"
    )


def _summarize_day(date: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(rows)
    buckets = _empty_buckets()
    by_cat: Dict[str, Dict[str, int]] = defaultdict(_empty_buckets)
    cat_count: Counter = Counter()
    for row in rows:
        buckets[row["key"]] += 1
        cat_count[row["category"]] += 1
        by_cat[row["category"]][row["key"]] += 1

    composition = [
        {"name": name, "count": count}
        for name, count in sorted(cat_count.items(), key=lambda item: (-item[1], item[0]))
    ]
    deviation = [
        {"key": key, "label": label, "count": buckets[key], "rate": _rate(buckets[key], total)}
        for key, label in _DEVIATION_ROWS
    ]
    by_category = []
    for item in composition:
        name, count = item["name"], item["count"]
        bucket = by_cat[name]
        entry = {"name": name, "count": count, "accuracy": _rate(bucket["accurate"], count)}
        for key in ("high1", "low1", "high2", "low2", "high3", "low3"):
            if bucket[key]:
                entry[key] = _rate(bucket[key], count)
        by_category.append(entry)

    return {
        "date": date,
        "label": _date_label(date),
        "valid": total,
        "accuracy": _rate(buckets["accurate"], total),
        "high1": _rate(buckets["high1"], total),
        "low1": _rate(buckets["low1"], total),
        "high2_low2": _rate(buckets["high2"] + buckets["low2"], total),
        "high3_low3": _rate(buckets["high3"] + buckets["low3"], total),
        "composition": composition,
        "deviation": deviation,
        "by_category": by_category,
        "conclusion": _conclusion(by_category),
    }


def accuracy_overview() -> Dict[str, Any]:
    days = [
        _summarize_day(date, rows)
        for date, rows in sorted(_collect_rows().items())
        if rows
    ]
    metrics = [
        {"key": "valid", "label": "有效作品数", "format": "int", "emphasize": False},
        {"key": "accuracy", "label": "分档准确率", "format": "pct", "emphasize": True},
        {"key": "high1", "label": "高 1 档", "format": "pct", "emphasize": False},
        {"key": "low1", "label": "低 1 档", "format": "pct", "emphasize": False},
        {"key": "high2_low2", "label": "高 2 档 + 低 2 档", "format": "pct", "emphasize": False},
        {"key": "high3_low3", "label": "高 / 低 3 档+", "format": "pct", "emphasize": False},
    ]
    for metric in metrics:
        metric["values"] = [day[metric["key"]] for day in days]
    return {
        "columns": [{"date": day["date"], "label": day["label"]} for day in days],
        "metrics": metrics,
        "days": {day["date"]: day for day in days},
        "latest": days[-1]["date"] if days else "",
    }
