"""评分服务端点选择与蓝绿切换。

活动端点持久化在 ``data/config/scoring_backend.json``（可用
``SCORING_BACKEND_FILE`` 覆盖），形状固定::

    {"schema_version": 1, "service_url": ..., "model_id": ..., "model_version": ...}

无文件时回退 ``SCORING_SERVICE_URL`` 默认端点（未知身份）；有文件则每次调用
重新读取并校验，malformed 直接报错不静默回退。切换 = 探测候选 ``/v1/ready``
→ 原子写文件；失败不动现有配置。不持久化任何凭据。
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

import requests
from pydantic import ValidationError

from app.common.redact import scrub
from app.scoring import settings
from contracts.scoring import Readiness

SCHEMA_VERSION = 1
_PROBE_TIMEOUT = (5.0, 10.0)
_switch_lock = threading.Lock()


class EndpointConfigError(RuntimeError):
    """端点配置损坏或候选服务不可用。"""


@dataclass(frozen=True)
class Endpoint:
    """一次调用起点的不可变端点快照；切换不影响在途请求。"""

    service_url: str
    model_id: Optional[str] = None
    model_version: Optional[str] = None
    deployment_id: Optional[str] = None


def auth_headers() -> Dict[str, str]:
    token = settings.service_token()
    return {"Authorization": f"Bearer {token}"} if token else {}


def normalize_service_url(url: str) -> str:
    """只允许 http/https 的 origin/basepath；禁内嵌凭证、query、fragment。"""
    text = (url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https"):
        raise EndpointConfigError("评分服务地址必须是 http/https")
    if parsed.username or parsed.password:
        raise EndpointConfigError("评分服务地址不允许内嵌凭证")
    if parsed.query or parsed.fragment:
        raise EndpointConfigError("评分服务地址不允许 query/fragment")
    if not parsed.netloc:
        raise EndpointConfigError("评分服务地址缺少主机")
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")


def _response_detail(resp: requests.Response) -> str:
    # 任何 JSON 形态（dict/list/str/null）或非 JSON 体都安全取 detail
    try:
        body = resp.json()
    except ValueError:
        detail = resp.text
    else:
        detail = body.get("detail") if isinstance(body, dict) else body
    return scrub(str(detail or ""))[:300]


def fetch_readiness(
    service_url: str, *, timeout: Tuple[float, float] = _PROBE_TIMEOUT
) -> Readiness:
    """GET {url}/v1/ready 并校验 v1 契约与 ready 标志；失败抛 EndpointConfigError。"""
    try:
        resp = requests.get(
            f"{service_url}/v1/ready",
            headers=auth_headers(),
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.Timeout:
        raise EndpointConfigError("候选评分服务探测超时 timeout")
    except requests.RequestException as exc:
        raise EndpointConfigError(
            f"候选评分服务连接失败 connection: {scrub(str(exc))[:200]}"
        )
    if resp.status_code in (401, 403):
        raise EndpointConfigError(f"候选评分服务鉴权失败 (HTTP {resp.status_code})")
    if resp.status_code != 200:
        raise EndpointConfigError(
            f"候选评分服务未就绪 (HTTP {resp.status_code}): {_response_detail(resp)}"
        )
    try:
        readiness = Readiness.model_validate(resp.json())
    except (ValueError, ValidationError) as exc:
        raise EndpointConfigError(
            f"候选评分服务协议不符: {scrub(str(exc))[:200]}"
        )
    if not readiness.ready:
        raise EndpointConfigError("候选评分服务未就绪")
    return readiness


def active_endpoint() -> Endpoint:
    """每次调用重新读取：无文件→默认端点；有文件→校验并返回冻结快照。"""
    path = settings.backend_file()
    if path.exists() and not path.is_file():
        raise EndpointConfigError(f"评分服务端点路径不是文件: {path}")
    if not path.is_file():
        return Endpoint(
            service_url=normalize_service_url(settings.default_service_url())
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise EndpointConfigError(f"评分服务端点文件无法解析: {path}")
    if (
        not isinstance(payload, dict)
        or type(payload.get("schema_version")) is not int
        or payload["schema_version"] != SCHEMA_VERSION
    ):
        raise EndpointConfigError(f"评分服务端点文件版本不符: {path}")
    try:
        url = normalize_service_url(str(payload["service_url"]))
    except (KeyError, TypeError, EndpointConfigError):
        raise EndpointConfigError(f"评分服务端点文件内容不完整: {path}")
    model_id = payload.get("model_id")
    model_version = payload.get("model_version")
    if (
        not isinstance(model_id, str)
        or not model_id.strip()
        or not isinstance(model_version, str)
        or not model_version.strip()
    ):
        raise EndpointConfigError(f"评分服务端点文件缺少模型身份: {path}")
    deployment_id = payload.get("deployment_id")
    if deployment_id is not None and (
        not isinstance(deployment_id, str) or not deployment_id.startswith("deployment_")
    ):
        raise EndpointConfigError("评分端点部署身份无效")
    return Endpoint(service_url=url, model_id=model_id, model_version=model_version, deployment_id=deployment_id)


def switch(url: str, expected_id: str = None,
           expected_version: str = None) -> Endpoint:
    """探测候选就绪后原子落盘；expected 钉住前后两次探测身份一致。"""
    normalized = normalize_service_url(url)
    with _switch_lock:
        readiness = fetch_readiness(normalized)
        if (expected_id is not None and readiness.model.id != expected_id) or (
                expected_version is not None
                and readiness.model.version != expected_version):
            raise EndpointConfigError("候选评分服务身份在探测间变化")
        endpoint = Endpoint(
            service_url=normalized,
            model_id=readiness.model.id,
            model_version=readiness.model.version,
        )
        _write_active(endpoint)
        return endpoint


def _write_active(endpoint: Endpoint) -> None:
    """同目录临时文件 + os.replace 原子写。"""
    path = settings.backend_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "service_url": endpoint.service_url,
        "model_id": endpoint.model_id,
        "model_version": endpoint.model_version,
    }
    if endpoint.deployment_id is not None:
        payload["deployment_id"] = endpoint.deployment_id
    tmp = tempfile.NamedTemporaryFile(
        "w", dir=str(path.parent), delete=False, encoding="utf-8"
    )
    try:
        with tmp:
            json.dump(payload, tmp, ensure_ascii=False)
        os.replace(tmp.name, path)
    except OSError as exc:
        Path(tmp.name).unlink(missing_ok=True)
        raise EndpointConfigError(
            f"评分服务端点写入失败: {scrub(str(exc))[:200]}"
        )
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise
