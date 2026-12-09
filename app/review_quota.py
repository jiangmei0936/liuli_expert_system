"""评分审判的每日推送配额。

专家端「待评审」不再把整库摊开：一共七个画种类别，每个专家每天每个类别只推
REVIEW_DAILY_QUOTA 张（默认 15 张，合计 105 张）。当天评完这一类就等第二天，
不会一上来就被几千张淹掉，也保证七个类别都有人看。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.config import REVIEW_CATEGORIES, review_daily_quota

# 新一代评分卡给的是「素描/色彩/速写创作」大类 + detail_type 细分
_GROUP_BY_ART_TYPE = {
    "sketch": "素描",
    "color": "色彩",
    "sketch_drawing": "速写/创作",
}
# 少数历史数据只给了 detail_type，没给大类，这里按大类口径兜底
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
    """把一条评分条目折算到七个类别之一；认不出来（如「未分类」老批次）返回 None。"""
    label = _clean(item.get("art_type_cn"))
    if label in REVIEW_CATEGORIES:
        return label
    detail = _clean(item.get("detail_type"))
    group = _GROUP_BY_ART_TYPE.get(_clean(item.get("art_type"))) or label
    if not group:
        return None
    return _DETAIL_CATEGORY.get((group, detail))


def used_today(reviews: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    """今天已经评掉的张数，按类别统计（reviews 需带上条目的画种字段）。"""
    used = {key: 0 for key in REVIEW_CATEGORIES}
    for row in reviews:
        key = category_of(row)
        if key in used:
            used[key] += 1
    return used


def pick_pending(
    rows: Sequence[Dict[str, Any]],
    *,
    used: Dict[str, int],
    reviewed: Set[str],
    quota: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int], Dict[str, int]]:
    """挑出今天还要推给这位专家的待审判条目。

    rows 已按专家反馈权重 / 批次 / 入库时间排好序，同一类别里先来的先推。
    每个类别今天推出去的总量（已评 + 本次推送）不超过配额。
    返回：(推送的条目, 各类别今日占用张数, 各类别本次推送张数)。
    """
    limit = quota or review_daily_quota()
    counts = {key: max(0, int(used.get(key, 0) or 0)) for key in REVIEW_CATEGORIES}
    pushed = {key: 0 for key in REVIEW_CATEGORIES}
    picked: List[Dict[str, Any]] = []
    for row in rows:
        if row.get("id") in reviewed:
            continue
        key = category_of(row)
        if key is None or counts[key] >= limit:
            continue
        counts[key] += 1
        pushed[key] += 1
        picked.append(row)
    return picked, counts, pushed


def quota_summary(
    *, used: Dict[str, int], pushed: Dict[str, int], quota: Optional[int] = None
) -> Dict[str, Any]:
    """给前端的配额明细：每类今天还剩多少张。"""
    limit = quota or review_daily_quota()
    categories = []
    for key in REVIEW_CATEGORIES:
        done = max(0, int(used.get(key, 0) or 0))
        wait = max(0, int(pushed.get(key, 0) or 0))
        categories.append(
            {
                "key": key,
                "quota": limit,
                "used": done,
                "pushed": wait,
                "remaining": max(0, limit - done - wait),
            }
        )
    return {
        "limit": limit,
        "daily_total": limit * len(REVIEW_CATEGORIES),
        "used": sum(item["used"] for item in categories),
        "pushed": sum(item["pushed"] for item in categories),
        "categories": categories,
    }
