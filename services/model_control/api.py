"""受控部署执行器 HTTP 面：私网/loopback Bearer 认证，固定接口，无任何自由输入。"""

from __future__ import annotations

import hmac

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field

from app.common.redact import scrub
from services.model_control import controller, settings

app = FastAPI(title="liuli-model-control", docs_url=None, redoc_url=None, openapi_url=None)


def _unauthorized() -> HTTPException:
    return HTTPException(status_code=401, detail="unauthorized")


async def _auth(request: Request) -> None:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise _unauthorized()
    token = header.removeprefix("Bearer ").strip()
    tokens = settings.tokens()
    if not token or not tokens or not any(hmac.compare_digest(token, valid) for valid in tokens):
        raise _unauthorized()


@app.on_event("startup")
def _startup() -> None:
    if not settings.tokens():
        raise RuntimeError("MODEL_CONTROL_TOKEN_FILE 缺失或为空，拒绝启动")
    settings.require_scorer_token()
    controller.acquire_instance_lock()
    controller.resolve_image_id()
    controller.recover()


@app.on_event("shutdown")
def _shutdown() -> None:
    controller.shutdown()


def _shape(record: dict | None) -> dict:
    if record is None:
        raise HTTPException(status_code=404, detail="not found")
    return {"ok": True, "candidate": record}


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, (FileExistsError, ValueError)):
        return HTTPException(status_code=409, detail=scrub(str(exc))[:300])
    return HTTPException(status_code=503, detail="controller 后端不可用")


@app.get("/v1/ready")
async def ready(_: None = Depends(_auth)) -> dict:
    payload = await run_in_threadpool(controller.readiness)
    return {"ok": True, **payload}


@app.post("/v1/candidates")
async def candidates_prepare(body: dict, _: None = Depends(_auth)) -> dict:
    try:
        record = await run_in_threadpool(controller.prepare, body or {})
    except Exception as exc:
        raise _error(exc)
    return {"ok": True, "candidate": record}


@app.get("/v1/candidates/{candidate_id}")
async def candidates_status(candidate_id: str, _: None = Depends(_auth)) -> dict:
    try:
        settings.safe_candidate_id(candidate_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found")
    record = await run_in_threadpool(controller.status, candidate_id)
    return _shape(record)


class StopBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict | None = None


@app.post("/v1/candidates/{candidate_id}/stop")
async def candidates_stop(candidate_id: str, body: StopBody | None = None,
                          _: None = Depends(_auth)) -> dict:
    try:
        settings.safe_candidate_id(candidate_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found")
    try:
        record = await run_in_threadpool(
            controller.stop, candidate_id, body.spec if body else None)
    except Exception as exc:
        raise _error(exc)
    return _shape(record)


@app.get("/v1/models/{model_id}/delete-plan")
async def models_delete_plan(model_id: str, _: None = Depends(_auth)) -> dict:
    try:
        plan = await run_in_threadpool(controller.delete_plan, model_id)
    except Exception as exc:
        raise _error(exc)
    return {"ok": True, "plan": plan}


class DeleteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm_model_id: str = Field(min_length=1, max_length=100)
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


@app.post("/v1/models/{model_id}/delete")
async def models_delete(model_id: str, body: DeleteBody,
                        _: None = Depends(_auth)) -> dict:
    try:
        receipt = await run_in_threadpool(
            controller.delete_model, model_id, body.confirm_model_id, body.plan_sha256)
    except Exception as exc:
        raise _error(exc)
    status = 200 if receipt.get("state") == "deleted" else 409
    if status != 200:
        raise HTTPException(status_code=409,
                            detail="; ".join(receipt.get("errors") or ["删除未完成"]))
    return {"ok": True, "receipt": receipt}
