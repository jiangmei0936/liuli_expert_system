"""管理端：评分服务端点查看与切换（蓝绿热插拔）。

所有路由都要管理员身份。GET 返回当前端点与就绪（绝不回显令牌）；PUT 探测
候选 ``/v1/ready`` 后原子切换，失败保留现有活动端点。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.common.redact import scrub
from app.scoring import endpoints
from app.scoring.service import health as service_health
from app.training import deployments as training_deployments
from app.training import publication as training_publication
from app.training.access import SingleAdmin

router = APIRouter(prefix="/api/admin/scoring-service", tags=["admin"])


class SwitchBody(BaseModel):
    service_url: str = Field(min_length=1)


def _endpoint_payload(ep: endpoints.Endpoint) -> dict:
    return {
        "service_url": ep.service_url,
        "model_id": ep.model_id,
        "model_version": ep.model_version,
    }


@router.get("")
def get_scoring_service(_admin: dict = Depends(require_admin)) -> dict:
    try:
        endpoint = _endpoint_payload(endpoints.active_endpoint())
        config_error = ""
    except endpoints.EndpointConfigError as exc:
        endpoint = None
        config_error = scrub(str(exc))[:300]
    return {
        "ok": True,
        "endpoint": endpoint,
        "config_error": config_error,
        "health": service_health(),
    }


@router.put("")
def switch_scoring_service(body: SwitchBody, admin: SingleAdmin) -> dict:
    """外部服务热切换：受管模型一律走模型库试评发布，不允许直接改端点。"""
    try:
        normalized = endpoints.normalize_service_url(body.service_url)
    except endpoints.EndpointConfigError as exc:
        raise HTTPException(400, scrub(str(exc))[:300])
    try:
        readiness = endpoints.fetch_readiness(normalized)
    except endpoints.EndpointConfigError as exc:
        raise HTTPException(502, scrub(str(exc))[:500])
    if readiness.model.id.startswith("model_"):
        raise HTTPException(
            409, "受管模型必须经模型库候选试评与发布，不允许直接切换端点")
    # 部署 DB 故障 fail closed：元数据中断期间绝不裸切换
    current = training_deployments.active()
    if current is not None:
        try:
            deployment = training_publication.activate(
                service_url=normalized, model_id=readiness.model.id,
                model_version=readiness.model.version, model_key=None,
                expected_deployment_id=current["id"], actor_id=str(admin["id"]),
                reason="external service switch")
        except ValueError as exc:
            raise HTTPException(409, scrub(str(exc))[:300])
        return {"ok": True, "endpoint": {
            "service_url": deployment["service_url"],
            "model_id": deployment["model_id"],
            "model_version": deployment["model_version"]}}
    # 尚无部署登记：保留原外部服务热切换行为，不猜测历史起点
    try:
        endpoint = endpoints.switch(
            normalized, expected_id=readiness.model.id,
            expected_version=readiness.model.version)
    except endpoints.EndpointConfigError as exc:
        raise HTTPException(502, scrub(str(exc))[:500])
    return {"ok": True, "endpoint": _endpoint_payload(endpoint)}
