"""训练任务管理员 API：配方 schema、worker 状态、任务生命周期与已保存报告。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.training import jobs, trainer_client
from app.training.access import SingleAdmin
from app.training.job_schemas import JobCreateBody
from contracts.training_recipe import TrainingRecipe

router = APIRouter(prefix="/api/admin/training")


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    if isinstance(exc, trainer_client.WorkerRejected):
        return HTTPException(409, f"训练 worker 拒绝：{exc}"[:300])
    if isinstance(exc, trainer_client.SubmissionUnknown):
        return HTTPException(502, "提交结果未知，请刷新任务状态而不是重复提交")
    if isinstance(exc, trainer_client.TrainerUnreachable):
        return HTTPException(502, f"训练 worker 不可达：{exc}"[:300])
    return HTTPException(400, str(exc))


@router.get("/recipes")
def recipe_schema(admin: SingleAdmin):
    """配方 schema 与默认值唯一来源是 contracts.TrainingRecipe。"""
    return {
        "ok": True,
        "schema": TrainingRecipe.model_json_schema(),
        "defaults": TrainingRecipe().model_dump(),
    }


@router.get("/trainer")
def trainer_status(admin: SingleAdmin):
    return {"ok": True, **jobs.trainer_status()}


@router.get("/jobs")
def list_jobs(admin: SingleAdmin):
    return {"ok": True, "items": jobs.list_jobs()}


@router.post("/jobs")
def create_job(body: JobCreateBody, admin: SingleAdmin):
    try:
        result = jobs.create(
            body.dataset_id, body.initial_model_id, body.mode,
            body.recipe, str(admin["id"]),
        )
    except Exception as exc:
        raise _fail(exc)
    return {"ok": True, **result}


@router.get("/jobs/{job_id}")
def job_detail(job_id: str, admin: SingleAdmin):
    record = jobs.detail(job_id)
    if record is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job": record}


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, admin: SingleAdmin):
    try:
        record = jobs.cancel(job_id, str(admin["id"]))
    except Exception as exc:
        raise _fail(exc)
    if record is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job": record}


@router.get("/jobs/{job_id}/log")
def job_log(job_id: str, admin: SingleAdmin):
    try:
        payload = jobs.log(job_id)
    except Exception as exc:
        raise _fail(exc)
    if payload is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, **payload}


@router.get("/jobs/{job_id}/report")
def job_report(job_id: str, admin: SingleAdmin):
    try:
        payload = jobs.report(job_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        # 报告/回执校验不通过（篡改、身份不符）：冲突而非普通参数错误
        raise HTTPException(409, str(exc)[:300])
    except Exception as exc:
        raise _fail(exc)
    if payload is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "report": payload}
