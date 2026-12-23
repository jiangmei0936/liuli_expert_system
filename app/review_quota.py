"""评分审判的每日推送配额。

专家端「待评审」按「专家累计最终分数段」缺档优先推送：以该专家**全部历史**审判
（disagree 用改后档、agree 用 AI 档）的累计分布作为基准，缺得越多的档推得越多。
每档先按 AI 档填充，AI 档推不满时按来源分兜底（优先级 徐澜 > 作业/考试），每档
设单档每日上限 MAX_PER_BAND，防止一个档吞掉全部额度；池子里某档不足时「推完就
推完」。每天总配额 120 张，评满即停。

今天评的不影响今天的推送（一天一批，基准不含今天）。
画种仍保留（用于展示标签），但不再作为推荐配额维度。
"""

from __future__ import annotations

import re

from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from app.config import REVIEW_BAND_RANGE, REVIEW_CATEGORIES, REVIEW_SCORE_BANDS, SOURCE_SCORER_PRIORITY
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


def _parse_score_range(band: str) -> Optional[Tuple[int, int]]:
    """把任意脏档位字符串解析成 (lo, hi) 分数区间；解析不出返回 None。

    兼容：连字符/波浪号 5 分档（60-64、60~64）、「分档」后缀（60-64分档）、
    「分」后缀 10 分宽档（60-69分）、开区间（60分以下、90分以上）。
    """
    s = (band or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d+)分以上$", s)
    if m:
        return (int(m.group(1)), 100)
    m = re.match(r"^(\d+)分以下$", s)
    if m:
        return (0, int(m.group(1)) - 1)
    s = s.replace("分档", "").replace("分", "")
    s = s.replace("~", "-").replace("～", "-")
    m = re.match(r"^(\d+)\s*-\s*(\d+)$", s)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo <= hi:
            return (lo, hi)
    return None


def source_band_set(band: str) -> Set[str]:
    """把评分者分档折算成 AI 11 档集合（分数区间与 AI 11 档区间求交）；解析不出返回空集。

    不依赖评分者，统一按「区间求交」处理，可覆盖作业/考试/徐澜的所有脏格式
    （0-59、95-100、50-59、60~64、60-64分档、70-79分、60分以下、90分以上 等）。
    """
    rng = _parse_score_range(band)
    if rng is None:
        return set()
    lo, hi = rng
    result: Set[str] = set()
    for b, (blo, bhi) in REVIEW_BAND_RANGE.items():
        if lo <= bhi and blo <= hi:
            result.add(b)
    return result


def pick_pending(
    rows: Sequence[Dict[str, Any]],
    *,
    used: Dict[str, int],
    reviewed: Set[str],
    reviewed_today: int = 0,
    daily_total: int = DAILY_TOTAL,
    max_per_band: int = MAX_PER_BAND,
    source_map: Optional[Dict[str, Tuple[str, str]]] = None,
) -> Tuple[List[Dict[str, Any]], Dict[str, int], Dict[str, int]]:
    """挑出今天还要推给这位专家的待审条目（累计缺档优先 + 单档封顶 + 来源分兜底）。

    rows 已按「最新优先」（batch_date DESC, created_at ASC）排好序。used 是该专家
    **全部历史**审判的最终分数段分布（缺档基准）。缺得越多权重越大；每档先按 AI 档
    填充，AI 档推不满时按来源分兜底（优先级 徐澜 > 作业/考试），每档封顶 max_per_band。
    池子推完就推完；一张图只归属一个档（缺档越多的档先拿），不重复推。今天已评
    （reviewed_today）占掉的名额从总量里扣掉。

    返回：(推送的条目, 累计各档分布, 各档本次推送张数)。
    """
    source_map = source_map or {}
    remaining = max(0, int(daily_total) - int(reviewed_today or 0))
    pushed = {key: 0 for key in SCORE_BANDS}
    if remaining <= 0:
        return [], used, pushed

    # 缺档权重：累计覆盖越多、权重越小（+1 保底，避免权重为 0）
    max_used = max(used.values(), default=0)
    weights = {band: (max_used - used.get(band, 0)) + 1 for band in SCORE_BANDS}

    # 主池（AI 档）+ 兜底池（评分者档，徐澜在作业/考试之前）
    ai_pool = {band: [] for band in SCORE_BANDS}
    fb_pool = {band: [] for band in SCORE_BANDS}  # list[(rank, row)]
    for row in rows:
        rid = row.get("id")
        if rid in reviewed:
            continue
        ai_band = band_of(row)
        if ai_band in ai_pool:
            ai_pool[ai_band].append(row)
        scorer, sband = source_map.get(rid, ("", ""))
        if scorer and sband:
            rank = (SOURCE_SCORER_PRIORITY.index(scorer)
                    if scorer in SOURCE_SCORER_PRIORITY else len(SOURCE_SCORER_PRIORITY))
            for b in source_band_set(sband):
                if b != ai_band:
                    fb_pool[b].append((rank, row))
    for b in SCORE_BANDS:
        fb_pool[b].sort(key=lambda x: x[0])  # 徐澜(0) 在 作业/考试(1) 前，同评分者保持原序

    # 缺档权重降序 → 分数段高→低；逐档按权重占比取，主池优先、兜底补齐
    order = sorted(SCORE_BANDS, key=lambda b: (-weights[b], SCORE_BANDS.index(b)))
    picked: List[Dict[str, Any]] = []
    assigned: Set[str] = set()
    budget = remaining
    for i, b in enumerate(order):
        if budget <= 0:
            break
        wsum = sum(weights[x] for x in order[i:]) or 1
        want = min(budget * weights[b] // wsum, max_per_band)
        take: List[Dict[str, Any]] = []
        for row in ai_pool[b]:
            if row["id"] in assigned:
                continue
            if len(take) >= want:
                break
            take.append(row)
        if len(take) < want:
            for _rank, row in fb_pool[b]:
                if row["id"] in assigned:
                    continue
                if len(take) >= want:
                    break
                take.append(row)
        for row in take:
            assigned.add(row["id"])
            picked.append(row)
            pushed[b] += 1
        budget -= len(take)

    # 整数取整误差：剩余预算按缺档顺序补足（仍受主池/兜底可用量与上限约束）
    for b in order:
        if budget <= 0:
            break
        if pushed[b] >= max_per_band:
            continue
        row = next((r for r in ai_pool[b] if r["id"] not in assigned), None)
        if row is None:
            row = next((r for _rank, r in fb_pool[b] if r["id"] not in assigned), None)
        if row is not None:
            assigned.add(row["id"])
            picked.append(row)
            pushed[b] += 1
            budget -= 1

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
