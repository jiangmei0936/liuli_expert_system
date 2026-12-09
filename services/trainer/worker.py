"""Trainer 执行引擎：worker 只经子进程调用 runner，一次一个任务。

Web 与 worker 都永不 import runner/模型/数据处理模块；runner 的输入是
冻结的 TrainingJobSpec 请求文件，输出是 runs/<id>/ 下的文件现场。
所有共享状态迁移（提交幂等、排队→运行、取消元数据）都在 _lock 下串行。
"""

from __future__ import annotations

import fcntl
import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path

from app.common.redact import scrub
from contracts.training_recipe import TrainingJobSpec
from services.trainer import settings

ACTIVE_STATES = ("queued", "running", "cancelling")
TERMINAL_STATES = ("succeeded", "failed", "cancelled", "interrupted")

_lock = threading.RLock()
_process: subprocess.Popen | None = None
_current_job: str | None = None
_dispatcher: threading.Thread | None = None
# 常驻调度线程的唤醒信号；wait 的周期兜底保证丢信号也能继续扫队列
_dispatch_event = threading.Event()
_shutdown = False
_instance_lock_fd: int | None = None


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _job_file(job_id: str) -> Path:
    return settings.job_dir(job_id) / "job.json"


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write_job(record: dict) -> None:
    path = _job_file(record["id"])
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False) + "\n")
    os.replace(temporary, path)


def _set_state(record: dict, state: str) -> dict:
    """调用方须持有 _lock：状态迁移与文件写入必须串行。"""
    record = dict(record)
    record["state"] = state
    record["updated_at"] = _utc()
    _write_job(record)
    return record


def load_job(job_id: str) -> dict | None:
    return _read_json(_job_file(job_id))


def list_jobs() -> list[dict]:
    root = settings.jobs_root()
    if not root.is_dir():
        return []
    jobs = []
    for entry in sorted(root.iterdir()):
        record = _read_json(entry / "job.json")
        if record:
            jobs.append(record)
    jobs.sort(key=lambda item: item["created_at"])
    return jobs


def _result_path(job_id: str) -> Path:
    return settings.run_dir(job_id) / "result.json"


def _cancel_marker(job_id: str) -> Path:
    marker = settings.run_dir(job_id) / "cancel.requested"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    return marker


def _final_state(job_id: str) -> str:
    result = _read_json(_result_path(job_id))
    if result and result.get("state") in ("succeeded", "failed", "cancelled"):
        return result["state"]
    if (settings.run_dir(job_id) / "cancel.requested").exists():
        # 子进程被终止而没来得及写回执：取消标记是管理员意图的最终依据
        return "cancelled"
    return "failed"


def _run_subprocess(record: dict) -> None:
    """调度线程专用：启动 runner 子进程并等待终态，只跑仓库内的 process_entry。

    _shutdown 检查、Popen 创建与 _process 发布在同一把锁内完成：
    shutdown() 不可能在“已判定继续”与“子进程诞生”之间穿插，
    也就不会漏杀一个它从没见过的子进程。
    """
    global _process, _current_job
    job_id = record["id"]
    request_path = settings.job_dir(job_id) / "request.json"
    log_path = settings.job_dir(job_id) / "runner.log"
    env = dict(os.environ)
    env["PYTHONPATH"] = str(settings.REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONUNBUFFERED"] = "1"
    process = None
    try:
        with _lock:
            if _shutdown:
                _set_state(record, "interrupted")
                return
            with log_path.open("ab") as log:
                process = subprocess.Popen(
                    [
                        settings.RUNNER_PYTHON, "-m", "services.trainer.process_entry",
                        "--parent-pid", str(os.getpid()),
                        "--request", str(request_path),
                        "--data-dir", str(settings.DATA_DIR),
                    ],
                    cwd=str(settings.REPO_ROOT), env=env,
                    stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=True,  # 独立进程组，取消/关停只杀这一组
                )
            _process, _current_job = process, job_id
        process.wait()
        record = load_job(job_id) or record
        with _lock:
            record = _set_state(record, _final_state(job_id))
    except Exception as exc:  # 子进程未能启动：记录失败，不再自动重试
        try:
            record = load_job(job_id) or record
            with _lock:
                _set_state(record, "failed")
            with log_path.open("ab") as log:
                log.write(f"worker dispatch error: {type(exc).__name__}: {scrub(str(exc))}\n".encode())
        except OSError:
            pass
    finally:
        with _lock:
            _process, _current_job = None, None


def _dispatch() -> None:
    """常驻单消费者循环：取任务与 queued→running 迁移在同一锁内完成。"""
    while not _shutdown:
        _dispatch_event.clear()
        record = None
        with _lock:
            for candidate in list_jobs():
                if candidate["state"] == "queued":
                    record = _set_state(candidate, "running")
                    break
        if record is None:
            _dispatch_event.wait(2.0)  # 无任务时挂起等待，set() 立即唤醒
            continue
        _run_subprocess(record)


def _ensure_dispatcher() -> None:
    global _dispatcher
    _dispatch_event.set()
    if _shutdown:
        return
    if _dispatcher is not None and _dispatcher.is_alive():
        return
    _dispatcher = threading.Thread(target=_dispatch, daemon=True, name="trainer-dispatch")
    _dispatcher.start()


def submit(spec_payload: dict) -> dict:
    """幂等提交：同 id 同请求体直接返回既有任务；同 id 不同体 → 409。

    全程持锁：load/compare/建目录/写记录串行，杜绝双写与半提交现场。
    """
    spec = TrainingJobSpec.model_validate(spec_payload)
    with _lock:
        existing = load_job(spec.id)
        if existing is not None:
            if existing.get("spec") == spec.model_dump():
                return existing
            raise ValueError("任务 ID 已被不同请求占用")
        record = {
            "id": spec.id, "state": "queued", "spec": spec.model_dump(),
            "cancel_requested": False,
            "created_at": _utc(), "updated_at": _utc(),
        }
        directory = settings.job_dir(spec.id)
        try:
            directory.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            # 目录存在但没有合法记录：视为被占用而不是覆盖历史现场
            raise FileExistsError(f"任务目录已存在：{spec.id}")
        _write_job(record)
        # runner 的请求文件独立于它自己写出的 output/request.json，互不覆盖
        (directory / "request.json").write_text(
            json.dumps(spec.model_dump(), ensure_ascii=False) + "\n")
        _ensure_dispatcher()
        return record


def status(job_id: str) -> dict | None:
    record = load_job(job_id)
    if record is None:
        return None
    run = settings.run_dir(job_id)
    progress = _read_json(run / "progress.json")
    result = _read_json(run / "result.json")
    return {
        **record, "progress": progress, "result": result,
        "events_relpath": f"training/runs/{job_id}/events.jsonl",
    }


def log(job_id: str) -> dict | None:
    record = load_job(job_id)
    if record is None:
        return None
    runner_log = settings.job_dir(job_id) / "runner.log"
    events = settings.run_dir(job_id) / "events.jsonl"
    chunks = []
    for path in (events, runner_log):
        try:
            size = path.stat().st_size
            # 先脱敏再按字节截取：读取略大于上限的尾部窗口，
            # 避免把密钥切成半截漏出，也避免 Unicode 字符数≠字节数。
            window = settings.LOG_CAP_BYTES * 4
            with path.open("rb") as handle:
                handle.seek(max(0, size - window))
                text = scrub(handle.read().decode("utf-8", "replace"))
            encoded = text.encode("utf-8", "replace")
            truncated = len(encoded) > settings.LOG_CAP_BYTES
            chunks.append({
                "source": path.name,
                "truncated": size > settings.LOG_CAP_BYTES or truncated,
                # ignore 丢弃起始处被切开的残缺 UTF-8，不产生替代字符占位
                "text": encoded[-settings.LOG_CAP_BYTES:].decode("utf-8", "ignore"),
            })
        except OSError:
            continue
    return {"job_id": job_id, "cap_bytes": settings.LOG_CAP_BYTES, "chunks": chunks}


def cancel(job_id: str, spec_payload: dict | None = None) -> dict | None:
    """取消任务；对尚未受理的提交持久化“取消墓碑”。

    - 无记录且未带 spec → None（路由层 404）。
    - 无记录但带了合法且同 id 的完整 TrainingJobSpec → 在上游受理之前
      就把意图固化为权威回执：state=cancelled + cancel_requested +
      request.json + cancel.requested 标记，绝不调度；此后同 id 同 spec
      的 submit 幂等返回该 cancelled 记录，异 spec 提交被拒（409）。
    - 已有记录且带了 spec → 必须与冻结 spec 逐字段一致，否则拒绝，
      防止把取消打到别的任务上。
    """
    provided = None
    if spec_payload is not None:
        provided = TrainingJobSpec.model_validate(spec_payload)
        if provided.id != job_id:
            raise ValueError("取消规格与任务 ID 不一致")
    with _lock:
        record = load_job(job_id)
        if record is None:
            if provided is None:
                return None
            record = {
                "id": job_id, "state": "cancelled",
                "spec": provided.model_dump(),
                "cancel_requested": True,
                "created_at": _utc(), "updated_at": _utc(),
            }
            directory = settings.job_dir(job_id)
            try:
                directory.mkdir(parents=True, exist_ok=False)
            except FileExistsError:
                raise FileExistsError(f"任务目录已存在：{job_id}")
            _write_job(record)
            (directory / "request.json").write_text(
                json.dumps(provided.model_dump(), ensure_ascii=False) + "\n")
            _cancel_marker(job_id)
            return record
        if provided is not None and record.get("spec") != provided.model_dump():
            raise ValueError("取消规格与冻结任务不一致")
        if record["state"] in TERMINAL_STATES:
            return record  # 终态幂等：不重复写标记
        # 标记先于状态迁移落盘：queued→running 竞态下 runner 起步也会自查退出
        _cancel_marker(job_id)
        if record["state"] == "queued":
            return _set_state(record, "cancelled")
        record = _set_state(record, "cancelling")
        process = _process if _current_job == job_id else None
    if process is None:
        # 状态是 running 但进程尚未发布到 _process：标记已写，
        # runner 起步检查点读到即退出，状态由调度线程收敛为 cancelled。
        return record
    # runner 每步/每评估批检查标记；先给宽限，再 SIGTERM，最后 SIGKILL
    try:
        process.wait(timeout=settings.CANCEL_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=5)  # 最终等待：确保终态落盘前进程确实退出
    except subprocess.TimeoutExpired:
        pass
    with _lock:
        record = load_job(job_id) or record
        if record["state"] in ("running", "cancelling"):
            record = _set_state(record, _final_state(job_id))
    return record


def acquire_instance_lock() -> None:
    """单实例约束：同一数据根只允许一个 worker 持有锁，防止双写/双跑 GPU。"""
    lock_path = settings.jobs_root() / "worker.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise RuntimeError(f"已有 worker 实例持有锁 {lock_path}，拒绝重复启动")
    global _instance_lock_fd
    _instance_lock_fd = fd


def recover() -> list[str]:
    """启动恢复：中断的 queued/running/cancelling 一律标 interrupted，绝不自动重启。"""
    interrupted = []
    settings.jobs_root().mkdir(parents=True, exist_ok=True)
    with _lock:
        for record in list_jobs():
            if record["state"] in ACTIVE_STATES:
                _set_state(record, "interrupted")
                interrupted.append(record["id"])
    if interrupted:
        for job_id in interrupted:
            try:
                with (settings.job_dir(job_id) / "runner.log").open("ab") as log:
                    log.write(b"worker restarted before completion; marked interrupted\n")
            except OSError:
                pass
    _ensure_dispatcher()
    return interrupted


def shutdown() -> None:
    """优雅关停：停调度、终止自己的活动进程组、标 interrupted，不自动重启。

    _shutdown 与 _process 快照在同一把锁内完成：_run_subprocess 也在同一
    锁里判定 _shutdown 并 Popen，因此不存在"已检查继续但没发布进程"的
    空档，shutdown 之后绝不会再有新子进程诞生。
    """
    global _shutdown, _instance_lock_fd
    with _lock:
        _shutdown = True
        process, job_id = _process, _current_job
    _dispatch_event.set()
    if process is not None and process.poll() is None and job_id:
        _cancel_marker(job_id)
        try:
            process.wait(timeout=settings.CANCEL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGTERM)
                process.wait(timeout=5)
            except (subprocess.TimeoutExpired, ProcessLookupError):
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
    if _dispatcher is not None:
        _dispatcher.join(timeout=3)
    with _lock:
        for record in list_jobs():
            if record["state"] in ACTIVE_STATES:
                _set_state(record, "interrupted")
    with _lock:
        fd = _instance_lock_fd
        _instance_lock_fd = None
    if fd is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        except OSError:
            pass
