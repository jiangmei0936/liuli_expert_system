"""评分队列：把上传进来的作品逐张送给独立评分服务。

管理员上传后条目是 pending，后台线程通过 HTTP 调用常驻评分服务，
写回分数与评语。
用户端只看得到 ready 的条目，所以不会碰到「打开了却还没分数」的空壳。
"""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict

from app.common.redact import scrub
from app.config import scoring_service_timeout, scoring_workers
from app.review_quota import category_of
from app.db import (
    claim_pending_score_item,
    count_score_items,
    data_file,
    reclaim_stale_scoring,
    requeue_retryable_failures,
    update_score_item,
)
from app.scoring.models import ArtEvalError
from app.scoring.service import score_image

logger = logging.getLogger("eval_image.scoring")

IDLE_SLEEP_SEC = 6.0
ERROR_SLEEP_SEC = 20.0
RETRY_SLEEP_SEC = 45.0
_RETRIABLE_SNIPPETS = (
    "429",
    "评画人数较多",
    "timeout",
    "timed out",
    "connection",
    "502",
    "503",
    "504",
    "temporarily",
    "max retries",
)


def _is_retriable(message: str) -> bool:
    text = (message or "").lower()
    return any(snippet.lower() in text for snippet in _RETRIABLE_SNIPPETS)


def score_one(item: Dict[str, Any]) -> str:
    """给一条评分条目打分并落库，返回最终状态。"""
    item_id = item["id"]
    path = data_file(item["relpath"])
    if not path.is_file():
        update_score_item(item_id, status="failed", error="图片文件缺失")
        return "failed"
    category = category_of(item)
    if category is None:
        # 本地模型不识别画种：未分类条目直接失败，不消耗评分调用
        update_score_item(
            item_id, status="failed", error="请选择画种后重新评分"
        )
        return "failed"

    try:
        result = score_image(path, user_id=f"audit-{item_id}")
    except ArtEvalError as exc:
        return _record_score_error(item_id, str(exc), unexpected=False)
    except Exception as exc:
        logger.exception("[Scoring] failed item=%s", item_id)
        return _record_score_error(item_id, str(exc), unexpected=True)

    card = result.card
    band_schema = "legacy_review_bands_v1"
    if isinstance(card, dict):
        # card 即 data 层：人工画种是权威分类，直接覆盖写入 metadata
        meta = card.setdefault("metadata", {})
        if isinstance(meta, dict):
            meta["review_category"] = category
            band_schema = meta.get("score_band_schema") or band_schema
    update_score_item(
        item_id,
        status=result.status,
        error=None,
        # 本地评分不产出 URL；平台按本地原图展示
        image_url=result.image_url or f"/media/score/{item_id}",
        # 原生模型不识别画种：模型留空时保留已有分类，绝不回写猜测值
        art_type=result.art_type or item.get("art_type") or "",
        art_type_cn=result.art_type_cn or item.get("art_type_cn") or "",
        detail_type=result.detail_type or item.get("detail_type") or "",
        ai_score_total=result.score_total,
        ai_score_label=result.score_label,
        ai_score_band_schema=band_schema,
        ai_grade=result.grade,
        ai_comment=result.comment,
        ai_card_json=json.dumps(card, ensure_ascii=False) if card else None,
        scored_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
    )
    return result.status


def _record_score_error(item_id: str, message: str, *, unexpected: bool) -> str:
    # 先脱敏再截断：异常文本可能带上游 SDK 的密钥/URL 凭证
    err = scrub(message or "评分失败")[:500]
    if _is_retriable(err):
        logger.warning("[Scoring] retry later item=%s err=%s", item_id, err)
        update_score_item(item_id, status="pending", error=f"排队重试：{err}")
        return "retry"
    if unexpected:
        logger.error("[Scoring] permanent failure item=%s err=%s", item_id, err)
    update_score_item(item_id, status="failed", error=err)
    return "failed"


def _stale_cutoff() -> str:
    # HTTP 读超时后再留 2 分钟缓冲回收平台任务；服务端评分可能仍在执行。
    grace = max(120.0, scoring_service_timeout() + 120.0)
    return (datetime.now() - timedelta(seconds=grace)).isoformat(timespec="seconds")


def _maybe_reclaim_stale(name: str) -> None:
    recovered = reclaim_stale_scoring(_stale_cutoff())
    if recovered:
        logger.warning("[Scoring:%s] requeued %s stale scoring jobs", name, recovered)


def _worker_loop(name: str) -> None:
    idle_rounds = 0
    while True:
        item = claim_pending_score_item()
        if not item:
            idle_rounds += 1
            if idle_rounds % 8 == 1:
                _maybe_reclaim_stale(name)
            time.sleep(IDLE_SLEEP_SEC)
            continue
        idle_rounds = 0
        logger.info("[Scoring:%s] scoring %s %s", name, item["id"], item["original_name"])
        try:
            status = score_one(item)
        except Exception:
            logger.exception("[Scoring:%s] unexpected failure item=%s", name, item["id"])
            update_score_item(item["id"], status="failed", error="评分线程异常")
            time.sleep(ERROR_SLEEP_SEC)
            continue
        logger.info("[Scoring:%s] %s -> %s", name, item["id"], status)
        if status == "retry":
            time.sleep(RETRY_SLEEP_SEC)


def start_workers() -> None:
    recovered = requeue_retryable_failures()
    pending = count_score_items("pending")
    logger.info(
        "[Scoring] starting %s workers, pending queue=%s requeued_failures=%s",
        scoring_workers(),
        pending,
        recovered,
    )
    for index in range(scoring_workers()):
        name = f"score-{index + 1}"
        threading.Thread(target=_worker_loop, args=(name,), daemon=True, name=name).start()
