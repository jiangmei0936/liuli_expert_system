"""评分审判的每日推送配额。

专家端「待评审」按「专家最终分数段」均衡推送 + 缺档倾斜：以昨天一整天该
专家的评分（disagree 用改后档、agree 用 AI 档）作为一批基准。每档先保底
MIN_PER_BAND 张（均衡兜底），剩余名额按「昨天缺档权重」分配——昨天评得
越少的档配额越多，但不会一档垄断，只是适当多推。每天总配额 120 张，评满即停。

今天评的不影响今天的推送（一天一批，动态实时调整不做）。
画种仍保留（用于展示标签），但不再作为推荐配额维度。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.config import REVIEW_CATEGORIES, REVIEW_SCORE_BANDS
from app.scoring.bands import LEGACY_SCHEMA, standard_band

# ── 画种折算（保留：用于展示画种标签，不再用于推荐配额）──
_GROUP_BY_ART_TYPE = {
    "sketch": "素描",
    "color": "色彩",
    "sketch_drawing": "速写/创作",
}
_DETAIL_CATEGORY = {
    ("素描", "真人头像"): "素描头像",
    ("素描", "头像"): "素描头像",
    ("素描", "石膏头像"): "素描头像",
    ("素描", "静物"): "素描静物",
    ("素描", "石膏静物"): "素描静物",
    ("色彩", "静物"): "色彩静物",
    ("色彩", "风景"): "色彩风景",
    ("速写/创作", "单人"): "单人速写",
    ("速写/创作", "多人"): "多人速写",
    ("速写/创作", "场景"): "场景速写",
}


def _clean(value: Any) -> str:
    return str(value or "").strip()


def category_of(item: Dict[str, Any]) -> Optional[str]:
    """把一条评分条目折算到七个画种之一；认不出来返回 None。仅用于展示标签。"""
    label = _clean(item.get("art_type_cn"))
    if label in REVIEW_CATEGORIES:
        return label
    detail = _clean(item.get("detail_type"))
    group = _GROUP_BY_ART_TYPE.get(_clean(item.get("art_type"))) or label
    if not group:
        return None
    return _DETAIL_CATEGORY.get((group, detail))


# ── 分数段（推荐配额维度）──
SCORE_BANDS = tuple(REVIEW_SCORE_BANDS)  # 11 档（95-98 … 50以下）

# 每专家每天总配额（一天一批）
DAILY_TOTAL = 120

# 每档保底张数（均衡兜底）：11 档 × 6 = 66 张保底，其余约 54 张作浮动池按缺档倾斜
MIN_PER_BAND = 6


def band_of(item: Dict[str, Any]) -> str:
    """把一条待评条目折算到 11 个 AI 分数段之一；折算不出（无分/越界）返回空串。"""
    schema = item.get("ai_score_band_schema") or LEGACY_SCHEMA
    return standard_band(item.get("ai_score_label"), item.get("ai_score_total"), schema)


def expert_band_of(review: Dict[str, Any]) -> str:
    """把一条审判折算到「专家最终分数段」：disagree 用改后档，agree 用 AI 档。"""
    schema = review.get("ai_score_band_schema") or LEGACY_SCHEMA
    if review.get("score_verdict") == "disagree":
        return standard_band(review.get("score_label_fixed"), review.get("score_value_fixed"), schema)
    return standard_band(review.get("ai_score_label"), review.get("ai_score_total"), schema)


def expert_hist(reviews: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """把一批审判统计成「专家最终分数段」分布（昨天一整天的评分）。"""
    hist = {key: 0 for key in SCORE_BANDS}
    for row in reviews:
        band = expert_band_of(row)
        if band in hist:
            hist[band] += 1
    return hist


def pick_pending(
    rows: Sequence[Dict[str, Any]],
    *,
    used: Dict[str, int],
    reviewed: Set[str],
    reviewed_today: int = 0,
    daily_total: int = DAILY_TOTAL,
    min_per_band: int = MIN_PER_BAND,
) -> Tuple[List[Dict[str, Any]], Dict[str, int], Dict[str, int]]:
    """挑出今天还要推给这位专家的待审条目（均衡保底 + 缺档倾斜）。

    rows 已按「最新优先」（batch_date DESC, created_at ASC）排好序。每档先保底
    min_per_band 张（均衡），剩余名额按「昨天缺档权重」分配——昨天评得越少的档
    配额越多，但每档都被保底兜住，不会一档垄断，只是适当多推。同档内保持最新
    顺序，档间缺档多的排前面。今天已评（reviewed_today）占掉的名额从总量里扣掉。

    返回：(推送的条目, 昨天各档分布, 各档本次推送张数)。
    """
    remaining = max(0, int(daily_total) - int(reviewed_today or 0))
    pushed = {key: 0 for key in SCORE_BANDS}
    if remaining <= 0:
        return [], used, pushed

    n_bands = len(SCORE_BANDS)
    # 缺档权重：昨天评得越少的档权重越大（+1 保底，避免权重为 0）
    max_hist = max(used.values(), default=0)
    weights = {band: (max_hist - used.get(band, 0)) + 1 for band in SCORE_BANDS}
    wsum = sum(weights.values()) or n_bands

    # 每档目标配额 = 保底 + 浮动池按权重分配
    base = min(int(min_per_band), remaining // n_bands)
    float_pool = max(0, remaining - base * n_bands)
    targets = {band: base + (float_pool * weights[band] // wsum) for band in SCORE_BANDS}
    # 整数取整误差：按权重降序逐个补足到 remaining
    leftover = remaining - sum(targets.values())
    for band in sorted(SCORE_BANDS, key=lambda b: -weights[b]):
        if leftover <= 0:
            break
        targets[band] += 1
        leftover -= 1

    # 待评图按档分组（排除已评、折算不出档的），组内保持最新优先（rows 原顺序）
    by_band = {band: [] for band in SCORE_BANDS}
    for row in rows:
        if row.get("id") in reviewed:
            continue
        band = band_of(row)
        if band in by_band:
            by_band[band].append(row)

    # 每档取 targets 张；档间缺档权重降序（缺档多的档排前面），组内最新优先
    picked: List[Dict[str, Any]] = []
    for band in sorted(SCORE_BANDS, key=lambda b: -weights[b]):
        for row in by_band[band][:targets.get(band, 0)]:
            picked.append(row)
            pushed[band] += 1
    return picked, used, pushed


def quota_summary(
    *,
    used: Dict[str, int],
    pushed: Dict[str, int],
    reviewed_today: int = 0,
    daily_total: int = DAILY_TOTAL,
) -> Dict[str, Any]:
    """给前端的配额明细：昨天各档评了多少、今天各档推送多少（缺档倾斜）。

    used          = 昨天专家最终分数段分布（缺档基准）
    pushed        = 今天各档推送分布
    reviewed_today = 今天已评总数（前端「已评 X/120」的口径）
    """
    max_used = max((used.get(key, 0) or 0) for key in SCORE_BANDS)
    categories = []
    for key in SCORE_BANDS:
        done = int(used.get(key, 0) or 0)
        wait = int(pushed.get(key, 0) or 0)
        categories.append(
            {
                "key": key,
                "used_yesterday": done,
                "pushed": wait,
                "deficit": max_used - done,
            }
        )
    return {
        "daily_total": int(daily_total),
        "used": int(reviewed_today or 0),
        "pushed": sum(item["pushed"] for item in categories),
        "categories": categories,
    }
