"""评分客户端：经 HTTP 调独立评分服务（常驻后端，v1 契约通信）。

``score_image`` 每次调用先取活动端点的不可变快照，multipart 上传图片字节到
``{endpoint}/v1/score``；客户端超时不杀死常驻模型——服务侧并发槽占满会回
429，平台按既有重试分类处理（429/503/timeout/connection 片段）。

``build_result`` 的 ready/gated 语义保持不变。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict

import requests
from pydantic import ValidationError

from app.common.redact import scrub
from app.config import bootstrap_env, scoring_service_timeout
from app.scoring import endpoints
from app.scoring.models import ArtEvalError, ScoreResult
from app.scoring.results import build_result
from app.training import deployments
from contracts.scoring import ScoreEnvelope

_CONNECT_TIMEOUT = 5.0


def _http_error(resp: requests.Response) -> str:
    # 数字码必须留在文本里：队列重试分类靠 429/502/503/504 等片段；
    # 任何 JSON 形态（dict/list/str/null）或非 JSON 体都要安全取 detail
    try:
        body = resp.json()
    except ValueError:
        detail = resp.text
    else:
        detail = body.get("detail") if isinstance(body, dict) else body
    return f"评分服务错误 HTTP {resp.status_code}: {scrub(str(detail or ''))[:300]}"


def request_score(image: Path, *, user_id: str) -> ScoreEnvelope:
    """向活动端点 POST /v1/score，返回校验过契约与身份的 v1 信封。"""
    endpoint = endpoints.active_endpoint()  # 调用起点的不可变快照
    raw = image.read_bytes()
    context = deployments.request_context(endpoint)  # 请求发出前冻结的部署来源
    files = {"file": (image.name, raw)}
    form = {"user_id": user_id}
    try:
        resp = requests.post(
            f"{endpoint.service_url}/v1/score",
            files=files,
            data=form,
            headers=endpoints.auth_headers(),
            timeout=(_CONNECT_TIMEOUT, scoring_service_timeout()),
            allow_redirects=False,
        )
    except requests.Timeout:
        raise ArtEvalError(
            f"评分服务请求超时 timeout（>{int(scoring_service_timeout())}s）"
        )
    except requests.ConnectionError as exc:
        raise ArtEvalError(
            f"评分服务连接失败 connection: {scrub(str(exc))[:200]}"
        )
    except requests.RequestException as exc:
        raise ArtEvalError(f"评分服务请求失败: {scrub(str(exc))[:200]}")
    if resp.status_code != 200:
        raise ArtEvalError(_http_error(resp))
    try:
        envelope = ScoreEnvelope.model_validate(resp.json())
    except (ValueError, ValidationError) as exc:
        raise ArtEvalError(f"评分服务响应协议不符: {scrub(str(exc))[:300]}")
    if endpoint.model_id and (
        envelope.model.id != endpoint.model_id
        or envelope.model.version != endpoint.model_version
    ):
        raise ArtEvalError(
            f"评分服务身份不符: 期望 {endpoint.model_id}@{endpoint.model_version}，"
            f"实际 {envelope.model.id}@{envelope.model.version}"
        )
    # 评分卡补后端溯源：任意合规后端的卡片都带 model 身份；不改
    # model_version / score 等既有字段；metadata 非 dict 时归一化并保留原值
    data = envelope.result.get("data") if isinstance(envelope.result, dict) else None
    if isinstance(data, dict) and ("score" in data or "total_score" in data):
        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            original = metadata
            metadata = {}
            if "metadata" in data:
                metadata["legacy_metadata"] = original
            data["metadata"] = metadata
        metadata["scoring_backend_id"] = envelope.model.id
        metadata["scoring_backend_version"] = envelope.model.version
        # 训练溯源字段一律由客户端按本地事实重写，服务端报什么都覆盖，杜绝来源伪造
        metadata["input_sha256"] = hashlib.sha256(raw).hexdigest()
        metadata["scoring_endpoint_url"] = endpoint.service_url
        if context and (context["model_id"], context["model_version"]) == (
            envelope.model.id,
            envelope.model.version,
        ):
            metadata["scoring_deployment_id"] = context["id"]
        else:
            metadata["scoring_deployment_id"] = None
    return envelope


def score_image(path: Path, *, user_id: str) -> ScoreResult:
    """完整链路：上传本地图片 → 评分服务 → 结构化（不 import 本地 runtime）。"""
    bootstrap_env()
    image = Path(path).resolve()
    envelope = request_score(image, user_id=user_id)
    return build_result(envelope.image_url, envelope.result)


def health() -> Dict[str, Any]:
    """评分服务就绪检查：查活动端点 /v1/ready，不 import runtime、不推理。"""
    try:
        endpoint = endpoints.active_endpoint()
    except endpoints.EndpointConfigError as exc:
        return {
            "mode": "service",
            "url": "",
            "ok": False,
            "detail": scrub(str(exc))[:300],
        }
    base = {"mode": "service", "url": endpoint.service_url}
    try:
        readiness = endpoints.fetch_readiness(endpoint.service_url)
    except endpoints.EndpointConfigError as exc:
        return {**base, "ok": False, "detail": scrub(str(exc))[:500]}
    ok = readiness.ready
    if endpoint.model_id and (
        readiness.model.id != endpoint.model_id
        or readiness.model.version != endpoint.model_version
    ):
        ok = False
        detail = (
            f"模型身份不符: 期望 {endpoint.model_id}@{endpoint.model_version}，"
            f"实际 {readiness.model.id}@{readiness.model.version}"
        )
    else:
        detail = readiness.detail or ("就绪" if ok else "未就绪")
    return {
        **base,
        "ok": ok,
        "detail": detail[:500],
        "model": readiness.model.model_dump(),
        "in_flight": readiness.in_flight,
    }
