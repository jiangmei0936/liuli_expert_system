"""模型生命周期 HTTP 面：全部 SingleAdmin，错误映射统一。"""

from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.training import controller_client, lifecycle
from app.training.access import SingleAdmin
from app.common.redact import scrub

router = APIRouter(prefix="/api/admin/training", tags=["training-lifecycle"])


def _map(exc: Exception) -> HTTPException:
    if isinstance(exc, LookupError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, controller_client.ControllerUnreachable):
        return HTTPException(status_code=503, detail=scrub(str(exc))[:300])
    return HTTPException(status_code=409, detail=scrub(str(exc))[:300])


@router.get("/lifecycle")
def lifecycle_overview(_: SingleAdmin) -> dict:
    return lifecycle.overview()


@router.post("/models/{model_id}/candidates")
def candidate_prepare(model_id: str, admin: SingleAdmin) -> dict:
    try:
        return {"candidate": lifecycle.prepare(model_id, str(admin["id"]))}
    except Exception as exc:
        raise _map(exc)


@router.get("/candidates/{candidate_id}")
def candidate_detail(candidate_id: str, _: SingleAdmin) -> dict:
    try:
        return {"candidate": lifecycle.sync_candidate(candidate_id)}
    except Exception as exc:
        raise _map(exc)


@router.post("/candidates/{candidate_id}/stop")
def candidate_stop(candidate_id: str, admin: SingleAdmin) -> dict:
    try:
        return {"candidate": lifecycle.stop_candidate(candidate_id, str(admin["id"]))}
    except Exception as exc:
        raise _map(exc)


@router.post("/candidates/{candidate_id}/trial")
async def candidate_trial(candidate_id: str, admin: SingleAdmin,
                          file: UploadFile = File(...)) -> dict:
    raw = await file.read(20 * 1024 * 1024 + 1)
    try:
        trial_row = await run_in_threadpool(
            lifecycle.trial, candidate_id, raw, file.filename or "trial",
            str(admin["id"]))
        return {"trial": trial_row}
    except Exception as exc:
        raise _map(exc)


class PublishBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_model_id: str = Field(min_length=1, max_length=100)
    expected_deployment_id: str = Field(min_length=1, max_length=100)


@router.post("/candidates/{candidate_id}/publish")
def candidate_publish(candidate_id: str, body: PublishBody,
                      admin: SingleAdmin) -> dict:
    try:
        return {"deployment": lifecycle.publish(
            candidate_id, body.confirm_model_id,
            body.expected_deployment_id, str(admin["id"]))}
    except Exception as exc:
        raise _map(exc)


class RollbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_deployment_id: str = Field(min_length=1, max_length=100)
    confirm_model_id: str = Field(min_length=1, max_length=100)


@router.post("/deployments/{deployment_id}/rollback")
def deployment_rollback(deployment_id: str, body: RollbackBody,
                        admin: SingleAdmin) -> dict:
    try:
        return {"deployment": lifecycle.rollback(
            deployment_id, body.expected_deployment_id,
            body.confirm_model_id, str(admin["id"]))}
    except Exception as exc:
        raise _map(exc)


@router.get("/models/{model_id}/delete-plan")
def model_delete_plan(model_id: str, _: SingleAdmin) -> dict:
    try:
        return {"plan": lifecycle.delete_plan_for(model_id)}
    except Exception as exc:
        raise _map(exc)


class DeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_model_id: str = Field(min_length=1, max_length=100)
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/models/{model_id}/delete")
def model_delete(model_id: str, body: DeleteBody, admin: SingleAdmin) -> dict:
    try:
        return {"receipt": lifecycle.delete_model(
            model_id, body.confirm_model_id, body.plan_sha256, str(admin["id"]))}
    except Exception as exc:
        raise _map(exc)
