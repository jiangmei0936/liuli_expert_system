"""model-control 受控执行器的私有客户端：固定路径、禁 redirect、错误脱敏。"""

from __future__ import annotations

import os
import re
from typing import Optional
from urllib.parse import urlparse

import requests

from app.common.redact import scrub
from app.scoring.endpoints import EndpointConfigError, normalize_service_url
from contracts.model_control import CandidateSpec

TIMEOUT = (5, 30)
ALLOWED_STATES = {
    "starting", "ready", "stopping", "stopped", "failed", "published",
}


class ControllerUnreachable(Exception):
    pass


class ControllerRejected(ControllerUnreachable):
    pass


def _base() -> str:
    raw = (os.environ.get("MODEL_CONTROL_URL") or "").strip()
    if not raw:
        raise ControllerUnreachable("MODEL_CONTROL_URL 未配置")
    try:
        return normalize_service_url(raw)
    except EndpointConfigError as exc:
        raise ControllerUnreachable("MODEL_CONTROL_URL 无效") from exc


def _token() -> str:
    token = (os.environ.get("MODEL_CONTROL_TOKEN") or "").strip()
    if token:
        return token
    token_file = (os.environ.get("MODEL_CONTROL_TOKEN_FILE") or "").strip()
    if not token_file:
        raise ControllerUnreachable("MODEL_CONTROL_TOKEN/TOKEN_FILE 均未配置")
    try:
        with open(token_file, encoding="utf-8") as source:
            for line in source:
                line = line.strip()
                if line and not line.startswith("#"):
                    return line
    except OSError as exc:
        raise ControllerUnreachable("MODEL_CONTROL_TOKEN_FILE 无法读取") from exc
    raise ControllerUnreachable("MODEL_CONTROL_TOKEN_FILE 为空")


def _safe_detail(value, token: str = "") -> str:
    text = str(value or "")
    if token:
        text = text.replace(token, "[redacted]")
    return re.sub(r"https?://[^\s'\"<>]+", "[service]", scrub(text))[:300]


def _request(method: str, path: str, body: Optional[dict]) -> dict:
    token = _token()
    try:
        response = requests.request(
            method, _base() + path,
            headers={"Authorization": f"Bearer {token}"},
            json=body, timeout=TIMEOUT, allow_redirects=False,
        )
    except ControllerUnreachable:
        raise
    except requests.RequestException as exc:
        raise ControllerUnreachable(f"model-control 不可达：{type(exc).__name__}") from exc
    status = response.status_code
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if status == 404:
        if method == "POST" and path == "/v1/candidates":
            raise ControllerRejected("model-control 不支持候选准备接口（HTTP 404）")
        raise LookupError(path)
    if 300 <= status < 400:
        raise ControllerUnreachable("model-control 返回重定向回执，拒绝跟随")
    if status == 401:
        raise ControllerRejected("model-control 拒绝访问（令牌）")
    if 400 <= status < 500:
        detail = payload.get("detail") if isinstance(payload, dict) else None
        raise ControllerRejected(
            f"model-control 拒绝：{_safe_detail(detail or status, token)}")
    if not 200 <= status < 300:
        raise ControllerUnreachable(f"model-control 回执未确认（HTTP {status}）")
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise ControllerUnreachable("model-control 回执格式异常")
    record = payload.get("candidate")
    if isinstance(record, dict) and isinstance(record.get("error"), str):
        record["error"] = _safe_detail(record["error"], token)
    return payload


def check_candidate(record: dict, expected: Optional[dict]) -> dict:
    """集中回执核对：id/spec/模型身份/规范化 URL 不符一律视为不可信回执。"""
    if (not isinstance(record, dict) or not isinstance(record.get("state"), str)
            or record["state"] not in ALLOWED_STATES):
        raise ControllerUnreachable("model-control 回执状态非法")
    try:
        spec = CandidateSpec.model_validate(record.get("spec")).model_dump()
    except ValueError as exc:
        raise ControllerUnreachable("model-control 回执规格非法") from exc
    if expected is not None and spec != expected:
        raise ControllerUnreachable("model-control 回执规格不符")
    if record.get("candidate_id") != spec["candidate_id"]:
        raise ControllerUnreachable("model-control 回执候选 ID 不符")
    if (record.get("model_id") != spec["model_id"]
            or record.get("model_version") != spec["inference_version"]):
        raise ControllerUnreachable("model-control 回执模型身份不符")
    record = dict(record)
    url = record.get("service_url")
    if url is not None:
        if not isinstance(url, str):
            raise ControllerUnreachable("model-control 回执服务地址非法")
        try:
            record["service_url"] = normalize_service_url(url)
        except EndpointConfigError as exc:
            raise ControllerUnreachable("model-control 回执服务地址非法") from exc
        if urlparse(record["service_url"]).path:
            raise ControllerUnreachable("候选服务地址必须为独立服务根地址")
    elif record["state"] in ("starting", "ready", "published"):
        raise ControllerUnreachable("model-control 回执缺少服务地址")
    if record.get("error") is not None and not isinstance(record["error"], str):
        raise ControllerUnreachable("model-control 回执错误字段非法")
    return record


def _candidate(payload: dict, expected: Optional[dict] = None) -> dict:
    record = payload.get("candidate")
    if not isinstance(record, dict):
        raise ControllerUnreachable("model-control 回执缺少 candidate")
    state = record.get("state")
    if not isinstance(state, str) or state not in ALLOWED_STATES:
        raise ControllerUnreachable("model-control 回执状态非法")
    return check_candidate(record, expected)


def ready() -> dict:
    return _request("GET", "/v1/ready", None)


def prepare(spec: dict) -> dict:
    return _candidate(_request("POST", "/v1/candidates", spec), expected=spec)


def candidate(candidate_id: str, expected: Optional[dict] = None) -> dict:
    return _candidate(
        _request("GET", f"/v1/candidates/{candidate_id}", None), expected)


def stop(candidate_id: str, spec: Optional[dict] = None) -> dict:
    body = {"spec": spec} if spec is not None else None
    return _candidate(
        _request("POST", f"/v1/candidates/{candidate_id}/stop", body),
        expected=spec)


def delete_plan(model_id: str) -> dict:
    payload = _request("GET", f"/v1/models/{model_id}/delete-plan", None)
    plan = payload.get("plan")
    if (not isinstance(plan, dict) or plan.get("model_id") != model_id
            or not re.fullmatch(r"[0-9a-f]{64}", str(plan.get("plan_sha256") or ""))
            or not isinstance(plan.get("files"), list)):
        raise ControllerUnreachable("model-control 删除计划身份或格式不符")
    return plan


def delete(model_id: str, confirm_model_id: str, plan_sha256: str) -> dict:
    payload = _request("POST", f"/v1/models/{model_id}/delete",
                       {"confirm_model_id": confirm_model_id, "plan_sha256": plan_sha256})
    receipt = payload.get("receipt")
    if not isinstance(receipt, dict):
        raise ControllerUnreachable("model-control 回执缺少 receipt")
    return receipt
