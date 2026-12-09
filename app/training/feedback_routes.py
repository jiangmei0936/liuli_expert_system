"""反馈核实与模型监控管理员 API：所有读数来自领域核心模块，路由不碰 SQL。"""

from __future__ import annotations

import math
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from app.training import deployments, feedback_store, monitor
from app.training.access import SingleAdmin
from app.training.catalog import RevisionConflict
from app.training.feedback_media import feedback_image
from app.training.p2_schemas import AdjudicateBody
from contracts.training import BANDS, CATEGORIES, UNCLASSIFIED

router = APIRouter(prefix="/api/admin/training")

_ADJUDICATION_STATES = ("accepted", "corrected", "excluded", "disputed")
_FEEDBACK_STATES = ("pending",) + _ADJUDICATION_STATES


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, RevisionConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    return HTTPException(400, str(exc))


@router.get("/monitor")
def model_monitor(admin: SingleAdmin):
    return {"ok": True, **monitor.snapshot()}


@router.post("/reminders/{reminder_id}/acknowledge")
def acknowledge_reminder(reminder_id: str, admin: SingleAdmin):
    try:
        monitor.acknowledge(reminder_id, str(admin["id"]))
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


@router.get("/deployments")
def list_deployments(admin: SingleAdmin):
    return {
        "ok": True,
        "active": deployments.active(),
        "history": deployments.history(),
    }


@router.get("/feedback")
def list_feedback(
    admin: SingleAdmin,
    state: Optional[str] = None,
    deployment_id: Optional[str] = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
):
    if state is not None and state not in _FEEDBACK_STATES:
        raise HTTPException(400, "未知核实状态")
    try:
        result = feedback_store.list_feedback(
            state=state or None,
            deployment_id=deployment_id or None,
            offset=offset,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "total": result["total"], "items": result["items"]}


@router.get("/feedback/{feedback_id}")
def feedback_detail(feedback_id: str, admin: SingleAdmin):
    dto = feedback_store.get_feedback(feedback_id)
    if dto is None:
        raise HTTPException(404, "反馈记录不存在")
    return {"ok": True, "feedback": dto}


@router.get("/feedback/{feedback_id}/image")
def feedback_picture(feedback_id: str, admin: SingleAdmin, thumbnail: bool = False) -> Response:
    dto = feedback_store.get_feedback(feedback_id)
    if dto is None:
        raise HTTPException(404, "反馈记录不存在")
    return feedback_image(dto, thumbnail)


@router.post("/feedback/{feedback_id}/adjudicate")
def adjudicate_feedback(feedback_id: str, body: AdjudicateBody, admin: SingleAdmin):
    from app.training import adjudication

    if body.state not in _ADJUDICATION_STATES:
        raise HTTPException(400, "未知核实状态")
    if body.state == "corrected":
        # D06：更正可以落到未分类（样本保留但不可训练），八档必须明确
        if body.category not in (*CATEGORIES, UNCLASSIFIED):
            raise HTTPException(400, "更正时必须选择规范画种或明确未分类")
        if body.label not in BANDS:
            raise HTTPException(400, "更正时必须选择八档")
    if body.point_score is not None and (
        not math.isfinite(body.point_score) or not 0 <= body.point_score <= 100
    ):
        raise HTTPException(400, "点分必须是 0-100 的有限数值")
    if not body.reason.strip():
        raise HTTPException(400, "核实原因不能为空")
    try:
        dto = adjudication.adjudicate(
            feedback_id,
            expected_seq=body.expected_seq,
            state=body.state,
            category=body.category,
            label=body.label,
            point_score=body.point_score,
            reason=body.reason.strip(),
            actor_id=str(admin["id"]),
        )
    except (RevisionConflict, ValueError, LookupError) as exc:
        raise _fail(exc) from exc
    return {"ok": True, "feedback": dto}
