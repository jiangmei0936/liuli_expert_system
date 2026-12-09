"""Cumulative teacher-rejection counts, independent of test-set accuracy."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable


def _instant(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("统计时间必须包含时区，不推测历史记录的部署来源")
    return result


def cumulative_feedback(rows: Iterable[dict[str, Any]], deployment: dict[str, Any]) -> dict[str, Any]:
    activated = _instant(deployment["activated_at"])
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if (
            row.get("deployment_id") != deployment["id"]
            or row.get("model_id") != deployment["model_id"]
            or row.get("model_version") != deployment["model_version"]
            or row.get("score_verdict") not in ("agree", "disagree")
            or not row.get("input_sha256")
            or not row.get("user_id") or not row.get("item_id")
        ):
            continue
        try:
            if _instant(row["created_at"]) < activated or _instant(row["predicted_at"]) < activated:
                continue
        except (ValueError, KeyError, TypeError):
            continue
        key = row["user_id"], row["item_id"]
        if key not in latest or row["seq"] > latest[key]["seq"]:
            latest[key] = row
    reviews = list(latest.values())
    image_count = len({row["input_sha256"] for row in reviews})
    count = len(reviews)
    rejected = sum(row["score_verdict"] == "disagree" for row in reviews)
    rate = rejected / count if count else None
    accepted = [row for row in reviews if row.get("adjudication_state") in ("accepted", "corrected")]
    verified_rejected = sum(row["score_verdict"] == "disagree" for row in accepted)
    return {
        "deployment_id": deployment["id"], "model_id": deployment["model_id"],
        "model_version": deployment["model_version"], "activated_at": deployment["activated_at"],
        "window": "since_deployment_activation", "minimum_images": 100, "threshold": 0.4,
        "review_count": count, "image_count": image_count, "disagree_count": rejected, "rate": rate,
        "status": "insufficient_samples" if image_count < 100 else ("alert" if rate is not None and rate >= 0.4 else "normal"),
        "verified_review_count": len(accepted),
        "verified_disagree_count": verified_rejected,
        "verified_rate": verified_rejected / len(accepted) if accepted else None,
        "unreviewed_count": sum(not row.get("adjudication_state") for row in reviews),
        "disputed_count": sum(row.get("adjudication_state") == "disputed" for row in reviews),
        "excluded_count": sum(row.get("adjudication_state") == "excluded" for row in reviews),
        "automatic_training": False,
    }
