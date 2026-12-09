"""Web → 独立 Trainer worker 的窄客户端：固定路径、固定超时、Bearer 令牌。

提交请求的传输失败（连接断/超时/5xx/畸形响应）不能等同于任务失败——worker 可能
已经登记了同一个 id。此时抛 SubmissionUnknown，由调用方原地轮询
同一 id，绝不重新生成第二个任务。4xx 是确定性拒绝（WorkerRejected）。
所有响应必须过结构校验（ok=true、job 形状、任务 id 一致、状态枚举合法），
不信任任意 JSON；重定向一律不跟随，3xx 不算成功。
所有错误文本经过脱敏、不带原始 URL/凭据。
"""

from __future__ import annotations

import os
from pathlib import Path

import requests

from app.common.redact import scrub

# worker 权威状态机；本地侧的 submitting/submission_unknown 等只存在于 Web 元数据
WORKER_STATES = {
    "queued", "running", "cancelling",
    "succeeded", "failed", "cancelled", "interrupted",
}


class TrainerUnreachable(RuntimeError):
    """worker 不可达或响应无法解析/校验：状态未知，不能假设任务未提交。"""


class SubmissionUnknown(TrainerUnreachable):
    """POST 提交后响应未到达/5xx/畸形：任务可能已入队，必须按同 id 原地确认。"""


class WorkerRejected(TrainerUnreachable):
    """worker 确定性拒绝（4xx）：任务未被接受，重试同 id 也无意义。"""


def _base() -> str:
    return os.environ.get("TRAINER_URL", "http://127.0.0.1:8077").rstrip("/")


def _token() -> str:
    token = os.environ.get("TRAINER_TOKEN", "")
    token_file = os.environ.get("TRAINER_TOKEN_FILE", "")
    if not token and token_file:
        try:
            for line in Path(token_file).read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    token = line
                    break
        except OSError:
            pass
    return token


def _headers() -> dict:
    return {"Authorization": f"Bearer {_token()}"}


def _detail(response) -> str:
    """提取 worker 的 detail 文本：脱敏、截断、绝不带原始 URL。"""
    detail = ""
    try:
        data = response.json()
        if isinstance(data, dict):
            detail = data.get("detail") or ""
            if isinstance(detail, list) and detail:
                first = detail[0]
                detail = first.get("msg", str(first)) if isinstance(first, dict) else str(first)
    except ValueError:
        pass
    if not isinstance(detail, str) or not detail:
        detail = f"HTTP {response.status_code}"
    return scrub(detail)[:200]


def _transport(exc: Exception) -> str:
    """传输错误只保留类型名：原始异常文本可能含完整 URL。"""
    return type(exc).__name__


def _require_ok(payload, exc_type) -> dict:
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise exc_type("worker 响应结构非法")
    return payload


def _require_job(payload, exc_type, job_id: str | None = None) -> dict:
    """{ok:true, job:{id,state,spec,...}} 形状校验；id 不一致/状态未知都拒绝。"""
    _require_ok(payload, exc_type)
    job = payload.get("job")
    if not isinstance(job, dict):
        raise exc_type("worker 响应缺少任务记录")
    if job_id is not None and job.get("id") != job_id:
        raise exc_type("worker 返回了不同的任务 ID")
    if not isinstance(job.get("state"), str) or job["state"] not in WORKER_STATES:
        raise exc_type("worker 返回了未知任务状态")
    if not isinstance(job.get("spec"), dict):
        raise exc_type("worker 返回的冻结规格无效")
    if any(job.get(key) is not None and not isinstance(job[key], dict)
           for key in ("result", "progress")):
        raise exc_type("worker 返回的任务回执或进度无效")
    return payload


def _get(path: str, timeout: float = 10.0) -> dict:
    try:
        response = requests.get(
            _base() + path, headers=_headers(), timeout=timeout,
            allow_redirects=False)
    except requests.RequestException as exc:
        raise TrainerUnreachable(_transport(exc)) from exc
    if response.status_code == 404:
        raise LookupError("worker 上没有该任务")
    if 400 <= response.status_code < 500:
        raise WorkerRejected(_detail(response))
    if response.status_code != 200:
        # 3xx 重定向与其他非 200 都不是成功响应
        raise TrainerUnreachable(f"HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise TrainerUnreachable("worker 返回了无法解析的响应") from exc
    return _require_ok(payload, TrainerUnreachable)


def _post(path: str, payload: dict | None, timeout: float) -> dict:
    try:
        response = requests.post(
            _base() + path, json=payload, headers=_headers(), timeout=timeout,
            allow_redirects=False)
    except requests.RequestException as exc:
        raise SubmissionUnknown(_transport(exc)) from exc
    if response.status_code == 404:
        raise LookupError("worker 上没有该任务")
    if 400 <= response.status_code < 500:
        raise WorkerRejected(_detail(response))
    if response.status_code != 200:
        raise SubmissionUnknown(f"HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise SubmissionUnknown("worker 返回了无法解析的响应") from exc
    return payload


def ready() -> dict:
    return _require_ok(_get("/v1/ready", timeout=5.0), TrainerUnreachable)


def submit(spec: dict) -> dict:
    try:
        payload = _post("/v1/jobs", spec, timeout=20.0)
    except LookupError as exc:
        raise WorkerRejected("worker 任务提交入口不存在") from exc
    _require_job(payload, SubmissionUnknown, spec.get("id"))
    return payload


def job(job_id: str) -> dict:
    payload = _get(f"/v1/jobs/{job_id}")
    _require_job(payload, TrainerUnreachable, job_id)
    return payload


def logs(job_id: str) -> dict:
    payload = _get(f"/v1/jobs/{job_id}/logs")
    if not isinstance(payload.get("chunks"), list):
        raise TrainerUnreachable("worker 日志响应结构非法")
    return payload


def cancel(job_id: str, spec: dict | None = None) -> dict:
    """取消；带上冻结 spec 时 worker 会在受理前建立取消墓碑。"""
    payload = _post(f"/v1/jobs/{job_id}/cancel", spec, timeout=30.0)
    _require_job(payload, SubmissionUnknown, job_id)
    return payload
