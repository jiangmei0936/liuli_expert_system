"""把评画任务结果拆成结构化评分结果。

非手绘作品会被门禁拦截：``art_type_recognized=false``，只有说明文字没有评分
数据，归类为 ``gated``，不当失败重试；``success=false`` 或
``status_code>=400`` 是后端真失败，抛 ``ArtEvalError``，不混进 gated。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from app.common.redact import scrub
from app.config import LOW_BAND_LABEL
from app.scoring.models import ArtEvalError, ScoreResult


def _as_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _comment_from_evaluation(evaluation: Dict[str, Any]) -> str:
    """把结构化评价拼成一段可直接展示的评语（总分评价 + 细节 + 优点/不足/建议）。"""
    parts = []
    for key in ("overall_comment", "detailed_analysis"):
        text = str(evaluation.get(key) or "").strip()
        if text and text not in parts:
            parts.append(text)
    for title, key in (("优点", "strengths"), ("不足", "weaknesses"), ("建议", "suggestions")):
        items = [str(item).strip() for item in (evaluation.get(key) or []) if str(item).strip()]
        if items:
            parts.append(f"{title}：" + "；".join(items))
    return "\n\n".join(parts)


def build_result(image_url: str, result: Dict[str, Any]) -> ScoreResult:
    """把任务结果拆成结构化评分结果。门禁拦截（非手绘）归类为 gated。"""
    if not isinstance(result, dict):
        raise ArtEvalError("评分任务结果格式不正确")
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    message = str(result.get("message") or "").strip()

    # 后端显式失败（success=false / status_code>=400）按真错误抛出，
    # 不能误归进 gated：gated 只留给「识别为非手绘」这类业务拦截。
    # 数字状态码与 message 都保留：重试分类要靠 429/502/503/504 等片段。
    status_code = result.get("status_code")
    if result.get("success") is False or (
        isinstance(status_code, (int, float)) and not isinstance(status_code, bool)
        and status_code >= 400
    ):
        detail = message or "评分任务失败"
        if status_code is not None:
            detail = f"status_code={status_code} {detail}"
        # 先脱敏再截断：截断可能把密钥切成半截，半截值 DB 侧再脱敏也认不出来
        raise ArtEvalError(scrub(detail)[:500])

    if not result.get("art_type_recognized", True):
        brief = str(data.get("brief_description") or "").strip()
        return ScoreResult(
            status="gated",
            image_url=image_url,
            comment=brief or message or "评分系统未给出评分（可能不是手绘作品）",
        )

    score = data.get("score") if isinstance(data.get("score"), dict) else {}
    total_band = data.get("total_score") if isinstance(data.get("total_score"), dict) else {}
    evaluation = data.get("evaluation") if isinstance(data.get("evaluation"), dict) else {}
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}

    label = str(total_band.get("label") or "").strip()
    if not label:
        low, high = _as_float(total_band.get("min")), _as_float(total_band.get("max"))
        if low is not None and high is not None:
            label = f"{int(low)}-{int(high)}"

    # 原生模型细档在 50 分以下叫「30-50」/「other」，平台展示统一折到「50以下」
    # 桶；「other」是越界无档不虚构区间。只影响展示标签，不动 score.total /
    # prediction.pred_fine_score_band；legacy 结果（无 prediction）行为不变。
    is_native = isinstance(data.get("prediction"), dict)
    raw_total = _as_float(score.get("total"))
    if is_native and label == "other":
        label = ""
    if is_native and raw_total is not None and raw_total < 50:
        label = LOW_BAND_LABEL

    if not score and not label:
        # 既没分数也没档位：按门禁处理，别把空壳塞进审判池
        return ScoreResult(
            status="gated",
            image_url=image_url,
            comment=message or "评分系统未给出评分数据（可能不是手绘作品）",
        )

    return ScoreResult(
        status="ready",
        image_url=image_url,
        comment=_comment_from_evaluation(evaluation) or message,
        score_total=_as_float(score.get("total")),
        score_label=label,
        grade=str(score.get("grade") or "").strip(),
        art_type=str(metadata.get("art_type") or "").strip(),
        art_type_cn=str(metadata.get("art_type_cn") or "").strip(),
        detail_type=str(metadata.get("detail_type") or "").strip(),
        card=data,
    )
