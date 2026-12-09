"""Teacher proposals are not administrator decisions or point-score regression labels."""

from __future__ import annotations

import json
import math
import re

from contracts.training import CATEGORIES, LABEL_TO_ID, UNCLASSIFIED, band_for_score


def label_from_legacy(label: str, point=None) -> str | None:
    if isinstance(point, (int, float)) and not isinstance(point, bool) and math.isfinite(point):
        return band_for_score(point) if 0 <= point <= 100 else None
    if label in LABEL_TO_ID:
        return label
    if label in ("50以下", "50以下（含）", "<50"):
        return "0-59"
    match = re.fullmatch(r"(\d+)(?:[-~](\d+))?", str(label).strip())
    if not match:
        return None
    low, high = int(match[1]), int(match[2] or match[1])
    if 0 <= low <= high <= 100 and band_for_score(low) == band_for_score(high):
        return band_for_score(low)
    return None


def proposal(snapshot: dict, prediction: dict | None, category: str = "") -> dict:
    agreed = snapshot.get("score_verdict") == "agree"
    point = None if agreed else snapshot.get("score_value_fixed")
    if agreed:
        label = label_from_legacy(
            prediction["score_label"] if prediction else snapshot.get("ai_score_label", ""),
            prediction["score_total"] if prediction else snapshot.get("ai_score_total"),
        )
    else:
        label = label_from_legacy(snapshot.get("score_label_fixed", ""), point)
    return {
        "category": category if category in CATEGORIES else UNCLASSIFIED,
        "label": label, "point_score": point,
        "label_type": "AGREE_ONLY" if agreed else ("POINT" if point is not None else "BAND"),
        "weight": 0.5 if agreed else 1.0,
    }


def dto(row) -> dict:
    result = dict(row)
    result["snapshot"] = json.loads(result.pop("snapshot_json"))
    prediction = {
        "score_label": result.get("prediction_label"), "score_total": result.get("prediction_score"),
    } if result.get("prediction_id") else None
    snapshot_category = result["snapshot"].get("review_category", result.get("review_category"))
    result["proposal"] = proposal(
        result["snapshot"], prediction, snapshot_category or "",
    )
    result["review_category"] = snapshot_category
    result["review_category_origin"] = result["snapshot"].get("review_category_origin", "legacy_current_item")
    return result
