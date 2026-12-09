"""Trainer worker HTTP API：仅内网/回环 + Bearer 令牌，不接受外部身份。

所有 /v1 端点（含存活探针）都强制 `Authorization: Bearer <token>`；
令牌文件缺失或为空时启动即失败，绝不以空白名单运行。
"""

from __future__ import annotations

import hmac
import json
import logging

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from services.trainer import settings, worker

logger = logging.getLogger("eval_image.trainer")

app = FastAPI(title="liuli-trainer-worker", docs_url=None, redoc_url=None, openapi_url=None)
_bearer = HTTPBearer(auto_error=False)


def require_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "需要 Bearer 令牌")
    tokens = settings.tokens()
    if not tokens or not any(
        hmac.compare_digest(credentials.credentials, token) for token in tokens
    ):
        raise HTTPException(401, "令牌无效")


@app.exception_handler(ValueError)
async def value_error(request: Request, exc: ValueError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.post("/v1/jobs", dependencies=[Depends(require_token)])
def submit_job(spec: dict):
    try:
        record = worker.submit(spec)
    except FileExistsError:
        raise HTTPException(409, "任务目录已存在")
    except ValueError as exc:
        message = str(exc)
        if "占用" in message:
            raise HTTPException(409, message)
        raise HTTPException(422, message)
    return {"ok": True, "job": record}


@app.get("/v1/jobs", dependencies=[Depends(require_token)])
def jobs():
    return {"ok": True, "items": worker.list_jobs()}


@app.get("/v1/jobs/{job_id}", dependencies=[Depends(require_token)])
def job_detail(job_id: str):
    record = worker.status(job_id)
    if record is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job": record}


@app.get("/v1/jobs/{job_id}/logs", dependencies=[Depends(require_token)])
def job_logs(job_id: str):
    payload = worker.log(job_id)
    if payload is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, **payload}


@app.post("/v1/jobs/{job_id}/cancel", dependencies=[Depends(require_token)])
async def job_cancel(job_id: str, request: Request):
    """取消；可选请求体是完整 TrainingJobSpec（受理前取消要建墓碑）。"""
    body = None
    raw = await request.body()
    if raw:
        try:
            body = json.loads(raw)
        except ValueError:
            raise HTTPException(422, "取消请求体必须是合法 JSON 对象")
        if not isinstance(body, dict):
            raise HTTPException(422, "取消请求体必须是完整 TrainingJobSpec")
    try:
        record = await run_in_threadpool(worker.cancel, job_id, body)
    except FileExistsError:
        raise HTTPException(409, "任务目录已存在")
    except ValueError as exc:
        message = str(exc)
        if "不一致" in message:
            raise HTTPException(409, message)
        raise HTTPException(422, message)
    if record is None:
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job": record}


@app.get("/v1/ready", dependencies=[Depends(require_token)])
def ready():
    """存活探针也要 Bearer：只回答活着，不报告队列内部状态。"""
    return {"ok": True}


@app.on_event("startup")
def startup():
    # 令牌缺失即失败：uvicorn 直接加载 app 的部署方式同样受约束
    if not settings.tokens():
        raise RuntimeError("TRAINER_TOKEN_FILE 必须提供至少一个 Bearer 令牌")
    worker.acquire_instance_lock()
    interrupted = worker.recover()
    if interrupted:
        logger.warning("[Trainer] recovered interrupted jobs=%s", interrupted)


@app.on_event("shutdown")
def shutdown():
    worker.shutdown()


def main() -> None:
    if not settings.tokens():
        raise SystemExit("TRAINER_TOKEN_FILE 必须提供至少一个 Bearer 令牌")
    uvicorn.run(app, host=settings.BIND, port=settings.PORT, log_level="info")


if __name__ == "__main__":
    main()
