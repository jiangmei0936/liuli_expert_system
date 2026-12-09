"""后台统计：审判覆盖率、修改率、分数偏移，用于判断模型该往哪调。

术语（评分审判部分）：
- 已审判  = 该用户对某张 ready 的评分条目提交过审判
- 修改率  = 分数或评价至少有一项判为不正确 / 已审判数
- 分数修改率 = 分数判为不正确 / 已审判数
- 评价修改率 = 评价判为不正确 / 已审判数
- 分数偏移 = 用户修正分 - AI 分；> 0 记为上调，< 0 记为下调
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.config import (
    LEGACY_BAND_RANGE,
    LEGACY_REVIEW_BANDS,
    REVIEW_BAND_RANGE,
    REVIEW_SCORE_BANDS,
)
from app.db import (
    all_evaluations,
    all_score_reviews,
    generate_batch_dates,
    list_items,
    list_score_items,
    list_users,
    score_batch_dates,
    score_reviews_by_user_ready,
)
from app.scoring.bands import LEGACY_SCHEMA, SIGLIP8_SCHEMA, review_bands, standard_band

# 新档表 + 合并前的历史细分档（历史标签按各自的真实区间取中点，不摊到「50以下」整段）
_BAND_RANGES = {**REVIEW_BAND_RANGE, **LEGACY_BAND_RANGE}


def band_midpoint(label: str) -> Optional[float]:
    span = _BAND_RANGES.get((label or "").strip())
    if not span:
        return None
    return (span[0] + span[1]) / 2


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _mean(values: List[float]) -> float:
    return round(sum(values) / len(values), 2) if values else 0.0


def _fixed_score(review: Dict[str, Any]) -> Optional[float]:
    """八档只用真实点分；旧联考数据保留历史中点估算口径。"""
    value = review.get("score_value_fixed")
    if value is not None:
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    if review.get("ai_score_band_schema") == SIGLIP8_SCHEMA:
        return None
    return band_midpoint(str(review.get("score_label_fixed") or ""))


def _ai_score(review: Dict[str, Any]) -> Optional[float]:
    value = review.get("ai_score_total")
    if value is not None:
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    if review.get("ai_score_band_schema") == SIGLIP8_SCHEMA:
        return None
    return band_midpoint(str(review.get("ai_score_label") or ""))


def _empty_deltas() -> Dict[str, Any]:
    return {
        "up_count": 0,
        "down_count": 0,
        "same_count": 0,
        "up_avg": 0.0,
        "down_avg": 0.0,
        "up_max": 0.0,
        "down_max": 0.0,
        "avg_delta": 0.0,
        "abs_avg_delta": 0.0,
    }


def _delta_summary(deltas: List[float]) -> Dict[str, Any]:
    if not deltas:
        return _empty_deltas()
    ups = [d for d in deltas if d > 0]
    downs = [d for d in deltas if d < 0]
    return {
        "up_count": len(ups),
        "down_count": len(downs),
        "same_count": len([d for d in deltas if d == 0]),
        "up_avg": _mean(ups),
        # 下调用正数表示「低了多少分」，前端直接读，不用再取绝对值
        "down_avg": _mean([abs(d) for d in downs]),
        "up_max": round(max(ups), 2) if ups else 0.0,
        "down_max": round(max(abs(d) for d in downs), 2) if downs else 0.0,
        "avg_delta": _mean(deltas),
        "abs_avg_delta": _mean([abs(d) for d in deltas]),
    }


def _review_metrics(reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    total = len(reviews)
    score_changed = [r for r in reviews if r.get("score_verdict") == "disagree"]
    comment_changed = [r for r in reviews if r.get("comment_verdict") == "disagree"]
    any_changed = [
        r
        for r in reviews
        if r.get("score_verdict") == "disagree" or r.get("comment_verdict") == "disagree"
    ]

    deltas: List[float] = []
    for review in score_changed:
        fixed = _fixed_score(review)
        original = _ai_score(review)
        if fixed is None or original is None:
            continue
        deltas.append(round(fixed - original, 2))

    return {
        "reviewed": total,
        "agree_count": total - len(any_changed),
        "changed_count": len(any_changed),
        "score_changed_count": len(score_changed),
        "comment_changed_count": len(comment_changed),
        "change_rate": _rate(len(any_changed), total),
        "score_change_rate": _rate(len(score_changed), total),
        "comment_change_rate": _rate(len(comment_changed), total),
        "score_delta": _delta_summary(deltas),
    }


def score_overview() -> Dict[str, Any]:
    """评分审判部分的全局统计。"""
    items = list_score_items()
    reviews = all_score_reviews()
    experts = list_users(include_admins=False)

    ready_ids = {item["id"] for item in items if item["status"] == "ready"}
    reviewed_ids = {r["item_id"] for r in reviews if r["item_id"] in ready_ids}
    reviewer_count = len({r["user_id"] for r in reviews})

    by_status: Dict[str, int] = {}
    for item in items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1

    metrics = _review_metrics([r for r in reviews if r["item_id"] in ready_ids])
    return {
        "total_items": len(items),
        "ready_items": len(ready_ids),
        "by_status": by_status,
        "reviewed_items": len(reviewed_ids),
        "untouched_items": len(ready_ids - reviewed_ids),
        "coverage_rate": _rate(len(reviewed_ids), len(ready_ids)),
        "reviewer_count": reviewer_count,
        "expert_count": len(experts),
        "active_expert_count": len([u for u in experts if not u["disabled"]]),
        # 一张图可能被多人审判，所以审判条数会大于被审判的图数
        **metrics,
    }


def generate_overview() -> Dict[str, Any]:
    """生图评价部分的全局统计。"""
    items = list_items()
    evaluations = all_evaluations()
    ready_ids = {item["id"] for item in items if item["status"] == "ready"}
    evaluated_ids = {e["item_id"] for e in evaluations if e["item_id"] in ready_ids}
    return {
        "total_items": len(items),
        "ready_items": len(ready_ids),
        "evaluations": len(evaluations),
        "evaluated_items": len(evaluated_ids),
        "untouched_items": len(ready_ids - evaluated_ids),
        "coverage_rate": _rate(len(evaluated_ids), len(ready_ids)),
        "reviewer_count": len({e["user_id"] for e in evaluations}),
    }


def per_user_stats() -> List[Dict[str, Any]]:
    """每个专家做了多少、改了多少、把分往哪个方向拉。管理员不参与评价，不进表。"""
    users = list_users(include_admins=False)
    items = list_score_items()
    ready_ids = {item["id"] for item in items if item["status"] == "ready"}
    gen_items = list_items()
    gen_ready = {item["id"] for item in gen_items if item["status"] == "ready"}

    reviews_by_user: Dict[str, List[Dict[str, Any]]] = {}
    for review in all_score_reviews():
        if review["item_id"] in ready_ids:
            reviews_by_user.setdefault(review["user_id"], []).append(review)

    evals_by_user: Dict[str, List[Dict[str, Any]]] = {}
    for evaluation in all_evaluations():
        if evaluation["item_id"] in gen_ready:
            evals_by_user.setdefault(evaluation["user_id"], []).append(evaluation)

    rows: List[Dict[str, Any]] = []
    for user in users:
        mine = reviews_by_user.get(user["id"], [])
        gen_mine = evals_by_user.get(user["id"], [])
        rows.append(
            {
                "user_id": user["id"],
                "username": user["username"],
                "disabled": user["disabled"],
                "created_at": user["created_at"],
                "score_pending": len(ready_ids) - len(mine),
                "generate_reviewed": len(gen_mine),
                "generate_pending": len(gen_ready) - len(gen_mine),
                **_review_metrics(mine),
            }
        )
    rows.sort(key=lambda row: (-row["reviewed"], row["username"]))
    return rows


def per_batch_stats() -> Dict[str, Any]:
    """按日批次：图片数量、评分状态、审判进度。"""
    reviews = all_score_reviews()
    reviewed_by_batch: Dict[str, set] = {}
    for review in reviews:
        batch = review.get("batch_date") or ""
        reviewed_by_batch.setdefault(batch, set()).add(review["item_id"])

    score_rows = []
    for row in score_batch_dates():
        batch = row["batch_date"]
        ready = int(row.get("ready") or 0)
        reviewed = len(reviewed_by_batch.get(batch, set()))
        score_rows.append(
            {
                **row,
                "reviewed": reviewed,
                "coverage_rate": _rate(reviewed, ready),
            }
        )
    return {"score": score_rows, "generate": generate_batch_dates()}


def score_distribution() -> List[Dict[str, Any]]:
    """AI 给出的分档分布，以及每档被改了多少 —— 定位模型在哪一档最不准。"""
    items = [item for item in list_score_items() if item["status"] == "ready"]
    reviews = all_score_reviews()
    label_by_item = {item["id"]: (item.get("ai_score_label") or "未定档") for item in items}

    buckets: Dict[str, Dict[str, Any]] = {}
    for label in label_by_item.values():
        bucket = buckets.setdefault(
            label, {"label": label, "items": 0, "reviewed": 0, "score_changed": 0, "deltas": []}
        )
        bucket["items"] += 1

    for review in reviews:
        label = label_by_item.get(review["item_id"])
        if not label:
            continue
        bucket = buckets[label]
        bucket["reviewed"] += 1
        if review.get("score_verdict") != "disagree":
            continue
        bucket["score_changed"] += 1
        fixed, original = _fixed_score(review), _ai_score(review)
        if fixed is not None and original is not None:
            bucket["deltas"].append(round(fixed - original, 2))

    rows = []
    for bucket in buckets.values():
        deltas = bucket.pop("deltas")
        rows.append(
            {
                **bucket,
                "score_change_rate": _rate(bucket["score_changed"], bucket["reviewed"]),
                "avg_delta": _mean(deltas),
            }
        )
    rows.sort(key=lambda row: row["label"], reverse=True)
    return rows


# ── 专家个人总结（今日 / 累计） ────────────────────────────────
# 每条审判按自己的预测快照分档，旧联考与八档不混用索引。
_BAND_INDEX = {label: index for index, label in enumerate(REVIEW_SCORE_BANDS)}


def _standard_band(label: Any, score: Any = None, *, schema=LEGACY_SCHEMA) -> str:
    return standard_band(label, score, schema)


def band_diff_distribution(reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    """人工分档与 AI 分档相差几档的分布。

    AI 给 85-89、专家改成 80-84 记「差 1 档」；改成 75-79 记「差 2 档」。
    专家没改档（认同），或只挑了同档具体分，记「同档」。
    """
    buckets = {"same": 0, "diff1": 0, "diff2": 0, "diff3plus": 0}
    unknown = 0
    for review in reviews:
        schema = review.get("ai_score_band_schema") or LEGACY_SCHEMA
        indices = {label: index for index, label in enumerate(review_bands(schema))}
        if not indices:
            unknown += 1
            continue
        ai_band = _standard_band(review.get("ai_score_label"), review.get("ai_score_total"), schema=schema)
        fixed_band = _standard_band(
            review.get("score_label_fixed"), review.get("score_value_fixed"), schema=schema,
        )
        if not fixed_band:
            if review.get("score_verdict") == "disagree":
                unknown += 1
                continue
            # 没有改档 = 认同 AI 的分档（只挑具体分也算同档）
            buckets["same"] += 1
            continue
        if not ai_band:
            unknown += 1
            continue
        diff = abs(indices[fixed_band] - indices[ai_band])
        if diff <= 0:
            buckets["same"] += 1
        elif diff == 1:
            buckets["diff1"] += 1
        elif diff == 2:
            buckets["diff2"] += 1
        else:
            buckets["diff3plus"] += 1
    return {**buckets, "unknown": unknown, "total": sum(buckets.values()) + unknown}


def _summary_block(reviews: List[Dict[str, Any]]) -> Dict[str, Any]:
    metrics = _review_metrics(reviews)
    return {
        "reviewed": metrics["reviewed"],
        "agree_count": metrics["agree_count"],
        "changed_count": metrics["changed_count"],
        "change_rate": metrics["change_rate"],
        "band_diff": band_diff_distribution(reviews),
    }


def user_score_summary(user_id: str, *, day: Optional[str] = None) -> Dict[str, Any]:
    """单个专家「今天」和「累计」的评审总结。

    只统计已拿到 AI 评分（ready）的条目，门控/失败的不算，和前台审判池口径一致。
    「今天」按首次提交时间（score_reviews.created_at）算，改判老条目不算今天新增。
    """
    reviews = score_reviews_by_user_ready(user_id)
    today_reviews = (
        [review for review in reviews if str(review.get("created_at") or "")[:10] == day]
        if day
        else []
    )
    return {
        "day": day or "",
        "today": _summary_block(today_reviews),
        "total": _summary_block(reviews),
    }
