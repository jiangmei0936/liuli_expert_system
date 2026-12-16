"""评分审判的每日推送配额。

专家端「待评审」按「专家累计最终分数段」缺档优先推送：以该专家**全部历史**审判
（disagree 用改后档、agree 用 AI 档）的累计分布作为基准，缺得越多的档推得越多。
每档设单档每日上限 MAX_PER_BAND，防止一个档吞掉全部额度；池子里某档不足时
「推完就推完」，被卡掉的名额让给其他缺档。每天总配额 120 张，评满即停。

今天评的不影响今天的推送（一天一批，基准不含今天）。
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

# 单档每日上限：最缺的档最多吃这么多，防止一个档垄断；被上限卡掉的名额让给其他缺档
MAX_PER_BAND = 30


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
    """把一批审判统计成「专家最终分数段」分布（累计覆盖口径）。"""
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
    max_per_band: int = MAX_PER_BAND,
) -> Tuple[List[Dict[str, Any]], Dict[str, int], Dict[str, int]]:
    """挑出今天还要推给这位专家的待审条目（累计缺档优先 + 单档封顶）。

    rows 已按「最新优先」（batch_date DESC, created_at ASC）排好序。used 是该专家
    **全部历史**审判的最终分数段分布（缺档基准）。缺得越多权重越大；每档额度先按
    权重比例分，再封顶到 min(池子供应, max_per_band)，被卡掉的名额回收重分给其他
    缺档。池子空的档直接跳过（推完就推完）。今天已评（reviewed_today）占掉的名额
    从总量里扣掉。

    返回：(推送的条目, 累计各档分布, 各档本次推送张数)。
    """
    remaining = max(0, int(daily_total) - int(reviewed_today or 0))
    pushed = {key: 0 for key in SCORE_BANDS}
    if remaining <= 0:
        return [], used, pushed

    # 缺档权重：累计覆盖越多、权重越小（+1 保底，避免权重为 0）
    max_used = max(used.values(), default=0)
    weights = {band: (max_used - used.get(band, 0)) + 1 for band in SCORE_BANDS}

    # 待评图按档分组（排除已评、折算不出档的），组内保持最新优先（rows 原顺序）
    by_band = {band: [] for band in SCORE_BANDS}
    for row in rows:
        if row.get("id") in reviewed:
            continue
        band = band_of(row)
        if band in by_band:
            by_band[band].append(row)
    pool = {band: len(by_band[band]) for band in SCORE_BANDS}

    # 分配：每档额度 = 权重占比，封顶 min(pool, max_per_band)；卡掉的名额回收重分，
    # 迭代直到额度分完或所有缺档都到顶。
    targets = {band: 0 for band in SCORE_BANDS}
    budget = remaining
    active = [b for b in SCORE_BANDS if pool[b] > 0]
    while budget > 0 and active:
        wsum = sum(weights[b] for b in active) or 1
        alloc = {b: budget * weights[b] // wsum for b in active}
        next_active = []
        progressed = False
        for b in active:
            cap = min(pool[b] - targets[b], max_per_band - targets[b])
            take = min(alloc[b], cap)
            if take > 0:
                targets[b] += take
                budget -= take
                progressed = True
            if targets[b] < pool[b] and targets[b] < max_per_band:
                next_active.append(b)
        active = next_active
        if not progressed:
            break

    # 整数取整误差：按缺档权重降序逐个补足剩余 budget（仍受池子与上限约束）
    for b in sorted(
        (b for b in SCORE_BANDS if pool[b] > targets[b] and max_per_band > targets[b]),
        key=lambda b: -weights[b],
    ):
        if budget <= 0:
            break
        targets[b] += 1
        budget -= 1

    # 档间排序：缺档权重降序 → 池子供应升序 → 分数段高→低；组内最新优先
    def order_key(band: str) -> Tuple[int, int, int]:
        return (-weights[band], pool[band], SCORE_BANDS.index(band))

    picked: List[Dict[str, Any]] = []
    for band in sorted(SCORE_BANDS, key=order_key):
        for row in by_band[band][:targets[band]]:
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
    """给前端的配额明细：累计各档评了多少、今天各档推送多少（缺档倾斜）。

    used          = 累计专家最终分数段分布（缺档基准）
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
                "covered": done,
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
