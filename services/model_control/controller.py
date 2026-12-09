"""受控部署执行器核心：固定标签的 Docker 生命周期，绝不执行任意命令/镜像/挂载。

职责边界：
- prepare 只做轻量回执核对（request/result/bundle 三处 id/sha/version 全等），
  不重新算指标；同 candidate_id 同 spec 幂等复用、异 spec 409；
- 候选容器只允许 spec 派生的 run/model 只读挂载 + 独立 scorer 令牌只读挂载，
  --read-only 根 + tmpfs 缓存、CPU2/内存12G/并发1，无 GPU 无宿主端口；
- 执行器永不写线上选择指针；stop/delete 前重读指针，命中目标一律拒绝；
- delete 只按 model_files_plan 列出的两个权重 unlink，永不 rmtree；
- 重启只核对已存在自管容器、恢复元数据，绝不自动拉起任何已停服务。
"""

from __future__ import annotations

import fcntl
import hashlib
from contextlib import contextmanager
import json
import os
import re
import threading
import time
from pathlib import Path

import requests

from app.common.redact import scrub
from contracts.model_control import CandidateSpec, model_files_plan
from services.model_control import settings

ACTIVE_STATES = ("preparing", "starting", "ready", "stopping", "published")
TERMINAL_STATES = ("stopped", "failed")
_lock = threading.RLock()
_instance_lock_fd = None
_docker = None
_docker_image_id = None
_shutdown_flag = False


@contextmanager
def _mutation_lock():
    """与 Web publication 共享的文件变更锁：先文件锁再 RLock，绝不反序。"""
    path = settings.control_root() / "lifecycle.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # 并发写同一路径时共享 .tmp 名会被对端 rename 抢走，必须独占临时名
    import tempfile

    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        dir_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _candidate_path(candidate_id: str) -> Path:
    return settings.control_root() / "candidates" / f"{settings.safe_candidate_id(candidate_id)}.json"


def _receipt_path(model_id: str) -> Path:
    return settings.control_root() / "delete_receipts" / f"{settings.safe_model_id(model_id)}.json"


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_candidate(candidate_id: str) -> dict | None:
    return _read_json(_candidate_path(candidate_id))


def _save_candidate(record: dict) -> dict:
    record = dict(record)
    record["updated_at"] = _utc()
    _atomic_write(_candidate_path(record["candidate_id"]), record)
    return record


def list_candidates() -> list[dict]:
    root = settings.control_root() / "candidates"
    if not root.is_dir():
        return []
    records = [item for item in (_read_json(path) for path in sorted(root.glob("*.json"))) if item]
    records.sort(key=lambda item: item.get("created_at") or "")
    return records


# ── 线上选择指针（共享控制目录里的文件，目录级挂载才能看到 os.replace 的新 inode）──


def _backend_file() -> Path:
    return settings.data_path(settings.BACKEND_RELPATH)


def backend_pointer() -> dict | None:
    """读取共享选择文件；文件缺失返回 None，损坏抛 ValueError。"""
    path = _backend_file()
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise ValueError(f"线上选择文件损坏：{type(exc).__name__}")
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        raise ValueError("线上选择文件版本不符")
    # 不完整指针不是「无引用」：stop/delete 必须 fail closed
    if (not isinstance(payload.get("service_url"), str)
            or not payload["service_url"].startswith(("http://", "https://"))
            or not isinstance(payload.get("model_id"), str)
            or not payload["model_id"].strip()
            or not isinstance(payload.get("model_version"), str)
            or not payload["model_version"].strip()):
        raise ValueError("线上选择文件内容不完整")
    return payload


def _pointer_blocks(model_id: str, service_url: str | None) -> str | None:
    """命中当前指针的目标一律拒绝；指针缺失=无引用，损坏=拒绝。"""
    pointer = backend_pointer()  # 损坏直接抛 ValueError → 409
    if not pointer:
        raise ValueError("线上选择文件缺失，无法证明目标未被引用，禁止变更")
    if pointer.get("model_id") == model_id:
        return "目标模型就是当前线上模型"
    if service_url and pointer.get("service_url") == service_url:
        return "目标候选服务就是当前线上服务"
    return None


# ── Docker：固定 SDK、固定标签、spec 派生挂载 ─────────────────────────────


def docker_client():
    global _docker
    if _docker is None:
        import docker
        _docker = docker.from_env()
    return _docker


def resolve_image_id() -> str:
    """启动时解析并钉住本地 image ID：后续一律按 ID 起容器，防标签漂移。"""
    global _docker_image_id
    if _docker_image_id is None:
        if not settings.SCORER_IMAGE:
            raise RuntimeError("MODEL_CONTROL_SCORER_IMAGE 未配置")
        _docker_image_id = docker_client().images.get(settings.SCORER_IMAGE).id
    return _docker_image_id


def _managed_containers(all_states: bool = False):
    """只列自己标签的容器；任何跨名字的容器一律不碰。"""
    filters = {"label": [f"{settings.MANAGED_LABEL}=true",
                         f"{settings.OWNER_LABEL}={settings.OWNER_ID}"]}
    return docker_client().containers.list(all=all_states, filters=filters)


def _container_for(candidate_id: str, model_id: str | None = None,
                   container_id: str | None = None):
    """owner+managed+candidate+model+名称+已知容器 ID 全吻合才算自己的。"""
    expected_name = candidate_container_name(candidate_id)
    for container in _managed_containers(all_states=True):
        labels = container.labels or {}
        if (labels.get(settings.CANDIDATE_LABEL) == candidate_id
                and labels.get(settings.OWNER_LABEL) == settings.OWNER_ID
                and (model_id is None
                     or labels.get(settings.MODEL_LABEL) == model_id)
                and (container_id is None or container.id == container_id)
                and container.name == expected_name):
            return container
    return None


def _claimed(candidate_id: str):
    """挂着本候选 label 的一切容器（含 owner/ID 不符的异端）：未清绝不报消失。"""
    return docker_client().containers.list(
        all=True,
        filters={"label": [f"{settings.CANDIDATE_LABEL}={candidate_id}"]})


def _candidate_env(spec: CandidateSpec) -> dict:
    env = {
        "SCORER_MODEL_KIND": "siglip2_ordinal8",
        "SCORER_BUNDLE": "/model",
        "SCORER_MODEL_ID": spec.model_id,
        "SCORER_EXPECTED_CHECKPOINT_SHA256": spec.checkpoint_sha256,
        "SCORER_DEVICE": "cpu",
        "SCORER_THREADS": "2",
        "SCORER_MAX_CONCURRENCY": "1",
        "SCORER_API_TOKEN_FILE": "/secrets/scorer.token",
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
    }
    if _synthetic_context():
        env["SCORER_ALLOW_SYNTHETIC"] = "1"
    return env


def _synthetic_context() -> bool:
    return settings.ALLOW_SYNTHETIC and (settings.DATA_DIR / settings.SYNTHETIC_MARKER).exists()


def candidate_container_name(candidate_id: str) -> str:
    return "liuli-cand-" + settings.safe_candidate_id(candidate_id)[-32:]


def _start_container(record: dict, spec: CandidateSpec) -> None:
    """后台线程：起容器 → 写回 container_id；失败只记 failed，绝不碰指针。"""
    name = candidate_container_name(spec.candidate_id)
    try:
        from docker.types import Mount
        # 状态核对、Docker create/start、container_id 发布与 stop 串行化：
        # 任何停止意图/shutdown 之后都不再发起 Docker 调用
        with _mutation_lock(), _lock:
            if _shutdown_flag:
                return
            tombstone = _read_json(_receipt_path(spec.model_id))
            if tombstone and tombstone.get("state") in (
                    "deleting", "deletion_failed", "deleted"):
                return  # 模型已入删除流程，绝不启动
            latest = load_candidate(spec.candidate_id) or record
            if latest["state"] != "starting":
                return  # 墓碑/停止意图已生效，绝不启动
            # Mount 对象才会被 SDK 序列化成 Source/Target/ReadOnly/Type
            container = docker_client().containers.run(
                resolve_image_id(),
                name=name,
                detach=True,
                network=settings.DOCKER_NETWORK or None,
                labels={
                    settings.MANAGED_LABEL: "true",
                    settings.OWNER_LABEL: settings.OWNER_ID,
                    settings.CANDIDATE_LABEL: spec.candidate_id,
                    settings.MODEL_LABEL: spec.model_id,
                },
                environment=_candidate_env(spec),
                mounts=[
                    Mount("/model", settings.host_bind(spec.bundle_relpath),
                          type="bind", read_only=True),
                    Mount("/secrets/scorer.token",
                          settings.scorer_token_host_source(),
                          type="bind", read_only=True),
                ],
                read_only=True,
                tmpfs={"/tmp": "rw,noexec,nosuid,size=256m"},
                nano_cpus=2_000_000_000,
                mem_limit="12g",
            )
            latest = load_candidate(spec.candidate_id) or record
            if latest["state"] == "starting":
                latest["container_id"] = container.id
                _save_candidate(latest)
            else:
                try:
                    container.stop(timeout=10)
                    container.remove()
                except Exception:
                    pass
    except Exception as exc:  # 起不来只影响本候选，不扩散
        with _lock:
            latest = load_candidate(spec.candidate_id) or record
            if latest["state"] == "starting":
                latest["state"] = "failed"
                latest["error"] = f"候选容器启动失败：{scrub(str(exc))[:300]}"
                _save_candidate(latest)


def _validate_run(spec: CandidateSpec) -> dict:
    """复用纯契约 validate_completed 核对 run/request/result，不加载模型。"""
    from contracts.training_recipe import TrainingJobSpec
    from contracts.training_artifacts import controlled_path, validate_completed

    run = controlled_path(settings.DATA_DIR, spec.run_relpath)
    request = _read_json(run / "request.json")
    if not request:
        raise ValueError("训练请求缺失")
    frozen = TrainingJobSpec.model_validate(request)
    if frozen.id != spec.job_id:
        raise ValueError("候选与训练任务 ID 不一致")
    result = _read_json(run / "result.json")
    if not result:
        raise ValueError("训练回执缺失")
    fields = validate_completed(settings.DATA_DIR, frozen, result)
    if (fields.get("id") != spec.model_id
            or fields.get("checkpoint_sha256") != spec.checkpoint_sha256):
        raise ValueError("候选模型/权重指纹与训练产物不一致")
    bundle = _read_json(run / "model" / "bundle.json")
    if not bundle or bundle.get("inference_version") != spec.inference_version:
        raise ValueError("候选推理版本与训练回执不一致")
    if bundle.get("synthetic_only") and not _synthetic_context():
        raise ValueError("合成模型只允许在合成验证环境中候选")
    if not bundle.get("deployment_ready") and not (
            bundle.get("synthetic_only") and _synthetic_context()):
        raise ValueError("模型尚未完成固定推理策略评估，不能候选")
    return bundle


def prepare(spec_payload: dict) -> dict:
    """受理候选：校验 spec → 持久化 → 异步起容器。同 id 同 spec 幂等复用。"""
    spec = CandidateSpec.model_validate(spec_payload)
    with _mutation_lock(), _lock:
        if _shutdown_flag:
            raise RuntimeError("controller 正在关闭")
        tombstone = _read_json(_receipt_path(spec.model_id))
        if tombstone and tombstone.get("state") in ("deleting", "deletion_failed",
                                                   "deleted"):
            raise ValueError("模型已有删除意图或已删除，不能候选")
        existing = load_candidate(spec.candidate_id)
        if existing is not None:
            if existing.get("spec") != spec.model_dump():
                raise FileExistsError("候选 ID 已被不同规格占用")
            return sync_candidate(existing)  # 幂等重放：返回最新观测
        bundle = _validate_run(spec)
        active_ids = {c["candidate_id"] for c in list_candidates()
                      if c.get("state") in ("starting", "ready", "published")}
        active_ids |= {c.labels.get(settings.CANDIDATE_LABEL)
                       for c in _managed_containers()}
        if len(active_ids - {None}) >= settings.MAX_MANAGED_ACTIVE:
            raise ValueError(f"最多 {settings.MAX_MANAGED_ACTIVE} 个并存候选（当前/回滚/新候选）")
        if not settings.DOCKER_NETWORK:
            raise RuntimeError("MODEL_CONTROL_DOCKER_NETWORK 未配置，候选服务将无法被平台访问")
        record = {
            "candidate_id": spec.candidate_id,
            "spec": spec.model_dump(),
            "state": "starting",
            "service_url": f"http://{candidate_container_name(spec.candidate_id)}:{settings.CANDIDATE_PORT}",
            "model_id": spec.model_id,
            "model_version": spec.inference_version,
            "synthetic_only": bool(bundle.get("synthetic_only")),
            "container_id": None, "error": None,
            "starting_since": time.time(),
            "created_at": _utc(), "updated_at": _utc(),
        }
        _save_candidate(record)
    threading.Thread(target=_start_container, args=(record, spec),
                     daemon=True, name=f"candidate-{spec.candidate_id[-8:]}").start()
    return record


def _probe_ready(record: dict) -> str:
    """starting 候选的存活核对：只接受预期 id/version，其余一律不就绪。"""
    container = _container_for(record["candidate_id"])
    if container is not None:
        try:
            container.reload()
        except Exception:
            pass
        if container.status in ("exited", "dead"):
            return "failed"
    # 就绪核对要带 Bearer：令牌保护的候选否则永远 starting
    headers = {}
    token = settings.scorer_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(
            record["service_url"] + "/v1/ready", headers=headers,
            timeout=5, allow_redirects=False)
    except requests.RequestException:
        response = None
    deadline = record.get("starting_since")
    expired = deadline is None or (
        time.time() - float(deadline)) > settings.READINESS_TIMEOUT
    if response is not None and response.status_code in (401, 403):
        return "failed"  # 鉴权拒绝是确定错误，不再等待
    if response is None or response.status_code != 200:
        if expired:
            return "failed"
        return "starting" if container is None or container.status not in ("exited", "dead") else "failed"
    try:
        payload = response.json()
    except Exception:
        payload = None
    model = payload.get("model") if isinstance(payload, dict) else None
    spec = record["spec"]
    if (isinstance(model, dict) and payload.get("ready") is True
            and model.get("id") == spec["model_id"]
            and model.get("version") == spec["inference_version"]):
        return "ready"
    if isinstance(payload, dict) and payload.get("ready") is True:
        return "failed"  # 就绪但身份/版本不符是确定错误
    if expired or (container is not None and container.status in ("exited", "dead")):
        return "failed"
    return "starting"


def sync_candidate(record: dict) -> dict:
    state = record["state"]
    if state == "starting":
        outcome = _probe_ready(record)
    elif state == "ready":
        container = _container_for(record["candidate_id"], record.get("model_id"),
                                   record.get("container_id"))
        gone = container is None
        if container is not None:
            try:
                container.reload()
                gone = container.status in ("exited", "dead")
            except Exception as exc:
                gone = type(exc).__name__ == "NotFound"
        outcome = "failed" if gone else "ready"
    else:
        return record
    if outcome == state:
        return record
    with _lock:
        latest = load_candidate(record["candidate_id"]) or record
        if latest["state"] == "starting" and outcome != "starting":
            latest["state"] = outcome
            if outcome == "failed":
                latest["error"] = "候选服务未通过身份核对"
            _save_candidate(latest)
        elif latest["state"] == "ready" and outcome == "failed":
            latest["state"] = "failed"
            latest["error"] = "候选服务已消失"
            _save_candidate(latest)
        return latest


def status(candidate_id: str) -> dict | None:
    record = load_candidate(candidate_id)
    if record is None:
        return None
    return sync_candidate(record)


def stop(candidate_id: str, spec_payload: dict | None = None) -> dict | None:
    """预受理停止墓碑 + 串行化容器清理；SDK 失败保持 stopping 可重试。"""
    with _mutation_lock(), _lock:
        record = load_candidate(candidate_id)
        if record is None:
            if spec_payload is None:
                return None
            spec = CandidateSpec.model_validate(spec_payload)
            if spec.candidate_id != candidate_id:
                raise ValueError("停止规格与候选 ID 不符")
            # 未知 ID + 完整匹配 spec → 持久墓碑，绝不启动
            record = {
                "candidate_id": candidate_id, "spec": spec.model_dump(),
                "state": "stopped", "service_url": None,
                "model_id": spec.model_id, "model_version": spec.inference_version,
                "synthetic_only": False, "container_id": None, "error": None,
                "stop_before_start": True,
                "created_at": _utc(), "updated_at": _utc(),
            }
            return _save_candidate(record)
        if spec_payload is not None:
            spec = CandidateSpec.model_validate(spec_payload)
            if record.get("spec") != spec.model_dump():
                raise FileExistsError("候选 ID 已被不同规格占用")
        if record["state"] == "stopped" and not _claimed(candidate_id):
            return record
        record = sync_candidate(record)
        if record["state"] == "stopped" and not _claimed(candidate_id):
            return record
        blocked = _pointer_blocks(record["model_id"], record.get("service_url"))
        if blocked:
            raise ValueError(blocked)
        container = _container_for(candidate_id, record["model_id"],
                                   record.get("container_id"))
        # 有未核实/不匹配的候选标签容器：保持 stopping，绝不报已停
        if container is None and _claimed(candidate_id):
            record["state"] = "stopping"
            record["error"] = "存在未核实的候选容器，未确认消失"
            _save_candidate(record)
            return record
        # 停止前在锁内复核活动量：就绪服务必须证明 in_flight==0
        activity_error = _activity_check(record, container)
        record["state"] = "stopping"
        if activity_error:
            record["error"] = activity_error
            _save_candidate(record)
            return record
        _save_candidate(record)
        error = None
        if container is not None:
            if container.status not in ("exited", "dead"):
                try:
                    container.stop(timeout=10)
                except Exception as exc:
                    error = f"容器停止失败：{scrub(str(exc))[:200]}"
            if error is None:
                try:
                    container.remove()
                except Exception as exc:
                    error = f"容器移除失败：{scrub(str(exc))[:200]}"
            if error is None:
                # 只有 docker NotFound(404) 证明消失；传输/其它错误不算
                try:
                    container.reload()
                    error = "容器未确认消失"
                except Exception as exc:
                    if type(exc).__name__ != "NotFound":
                        error = f"容器消失确认失败：{type(exc).__name__}"
        if error is None and _claimed(candidate_id):
            error = "仍有挂本候选标签的容器未清除"
        if error is not None:
            # 不假装已停：保持 stopping + 错误，可显式重试
            record["error"] = error
            _save_candidate(record)
            return record
        record["state"] = "stopped"
        record["error"] = None
        return _save_candidate(record)


def _activity_check(record: dict, container) -> str | None:
    """就绪服务必须有严格 int in_flight==0；starting/未就绪可取消。"""
    if container is None or container.status in ("exited", "dead", "created"):
        return None
    state = record.get("state")
    headers = {}
    token = settings.scorer_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = requests.get(
            record["service_url"] + "/v1/ready", headers=headers,
            timeout=5, allow_redirects=False)
    except requests.RequestException:
        # starting 且容器在跑但服务未起：模型可能未加载，可取消
        return None if state == "starting" else "候选服务活动量无法确认"
    if response.status_code in (401, 403):
        return "候选服务鉴权失败，不能证明空闲"
    try:
        payload = response.json()
    except Exception:
        payload = None
    model = payload.get("model") if isinstance(payload, dict) else None
    spec = record.get("spec") or {}
    in_flight = payload.get("in_flight") if isinstance(payload, dict) else None
    if (state in ("failed", "stopping", "starting", "preparing")
            and isinstance(model, dict)
            and model.get("id") == spec.get("model_id")
            and isinstance(in_flight, int) and not isinstance(in_flight, bool)
            and in_flight == 0
            and payload.get("ready") is False):
        # 失败加载的常驻进程：ready:false+身份吻合+零在途即可清理
        # （model.version 可为 'unloaded'，不要求匹配推理版本）
        return None
    if response.status_code != 200:
        return "候选服务未就绪，不能证明空闲"
    if payload is None:
        return "候选服务回执异常，不能证明空闲"
    if (not isinstance(model, dict)
            or model.get("id") != spec.get("model_id")
            or model.get("version") != spec.get("inference_version")):
        return "候选服务身份与登记不符"
    if not isinstance(in_flight, int) or isinstance(in_flight, bool):
        return "候选服务活动量缺失，不能证明空闲"
    if in_flight != 0:
        return "候选服务仍有在途评分请求"
    return None


# ── 模型权重删除：只 unlink 计划内的两个文件 ─────────────────────────────


def delete_plan(model_id: str) -> dict:
    settings.safe_model_id(model_id)
    prior = _read_json(_receipt_path(model_id))
    if prior is not None and prior.get("plan") and prior.get("state") != "deleted":
        # 未完成的删除返回原始冻结计划+进度，而不是剩余文件的新 hash
        plan = dict(prior["plan"])
        plan["progress"] = {"deleted": prior.get("deleted") or [],
                            "errors": prior.get("errors") or []}
        return plan
    return model_files_plan(settings.DATA_DIR, settings.safe_model_id(model_id))


def _containers_using_model(model_id: str) -> list:
    """只返回完全自有的候选容器：owner+candidate+model label 缺一不可。"""
    owned = []
    for container in _managed_containers(all_states=True):
        labels = container.labels or {}
        if (labels.get(settings.MODEL_LABEL) == model_id
                and labels.get(settings.OWNER_LABEL) == settings.OWNER_ID
                and labels.get(settings.CANDIDATE_LABEL)
                and container.name == candidate_container_name(
                    labels[settings.CANDIDATE_LABEL])):
            record = load_candidate(labels[settings.CANDIDATE_LABEL])
            if (record is not None and record.get("model_id") == model_id
                    and (not record.get("container_id")
                         or record["container_id"] == container.id)):
                owned.append(container)
    return owned


def _plan_sha(plan: dict) -> str:
    """与 model_files_plan 相同的规范化哈希：只算 model_id/files/logical_bytes。"""
    canonical = {key: plan.get(key)
                 for key in ("model_id", "files", "logical_bytes")}
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def delete_model(model_id: str, confirm_model_id: str, plan_sha256: str) -> dict:
    """CAS 删除；意图/资源复核/unlink/回执全部在同一把变更锁内完成。"""
    settings.safe_model_id(model_id)
    if confirm_model_id != model_id:
        raise ValueError("确认模型 ID 不一致")
    with _mutation_lock(), _lock:
        prior = _read_json(_receipt_path(model_id))
        if prior is not None and prior.get("state") == "deleted":
            if prior.get("plan_sha256") != plan_sha256:
                raise FileExistsError("该模型已有不同的删除回执")
            return prior
        resuming = prior is not None and prior.get("state") in (
            "deleting", "deletion_failed")
        if resuming:
            if prior.get("plan_sha256") != plan_sha256:
                raise FileExistsError("该模型已有不同的删除计划")
            plan = prior.get("plan")
            if (not isinstance(plan, dict)
                    or not isinstance(plan.get("files"), list)
                    or _plan_sha(plan) != plan_sha256):
                raise FileExistsError("持久化删除计划与确认哈希不符")
        else:
            prior = None
            plan = model_files_plan(settings.DATA_DIR, model_id)
            if plan["plan_sha256"] != plan_sha256:
                raise FileExistsError("删除计划已变化，请重新生成计划后确认")
        # 每次重试都重查线上指针：中途切换上的模型绝不删
        blocked = _pointer_blocks(model_id, None)
        if blocked:
            raise ValueError(blocked)
        using = _containers_using_model(model_id)
        foreign = [c for c in _managed_containers(all_states=True)
                   if (c.labels or {}).get(settings.MODEL_LABEL) == model_id
                   and c not in using]
        if foreign:
            raise ValueError("存在无法核实为自有候选的模型容器，拒绝删除")
        live = [c for c in using
                if c.status in ("running", "created", "restarting", "paused")]
        if live:
            raise ValueError("仍有运行中或活动的自管候选挂载该模型")
        # 只移除完全自有的已退出容器；移除失败就不动权重
        for container in using:
            try:
                container.remove()
            except Exception as exc:
                raise ValueError(
                    f"残留容器清理失败，权重未删除：{scrub(str(exc))[:200]}")
        if prior is None:
            # 任何文件效果之前持久化+fsync 删除意图
            _atomic_write(_receipt_path(model_id), {
                "model_id": model_id, "plan_sha256": plan_sha256,
                "state": "deleting", "plan": plan,
                "deleted": [], "errors": [], "updated_at": _utc()})
            prior = {"deleted": []}
        original = {item["relpath"]: item for item in plan["files"]}
        already = set(prior.get("deleted") or [])
        # 已标记删除的文件重新出现：冲突，绝不再次删除
        errors = []
        for relpath in sorted(already):
            path = settings.data_path(relpath)
            if path.exists() or path.is_symlink():
                errors.append(f"{relpath}: 已删除文件重新出现")
        # 符号链接守卫与实况清单：重跑 model_files_plan（流式 sha256），
        # 当前文件必须是原始计划的精确子集（sha256+bytes 全等）
        fresh = model_files_plan(settings.DATA_DIR, model_id)
        deleted = list(prior.get("deleted") or [])
        for item in fresh["files"]:
            relpath = item["relpath"]
            expected = original.get(relpath)
            if (expected is None
                    or expected.get("sha256") != item.get("sha256")
                    or expected.get("bytes") != item.get("bytes")):
                errors.append(f"{relpath}: 与冻结计划不符（新增或已变化）")
                continue
            if relpath in already:
                continue  # 已按重新出现计入冲突，绝不再删
            path = settings.data_path(relpath)
            try:
                path.unlink()
                deleted.append(relpath)
            except FileNotFoundError:
                deleted.append(relpath)  # 确认缺失幂等
            except Exception as exc:
                errors.append(f"{relpath}: {type(exc).__name__}")
        receipt = {
            "model_id": model_id, "plan_sha256": plan_sha256,
            "state": "deleted" if not errors else "deletion_failed",
            "plan": plan,
            "deleted": deleted, "errors": errors, "updated_at": _utc(),
        }
        _atomic_write(_receipt_path(model_id), receipt)
        return receipt


# ── 单实例锁 / 就绪 / 恢复 ───────────────────────────────────────────────


def acquire_instance_lock() -> None:
    """单实例约束锁在控制子卷：与 Web 的 lifecycle.lock 互不嵌套。"""
    lock_path = settings.control_root() / "controller.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise RuntimeError("已有 model-control 实例持有锁，拒绝重复启动")
    global _instance_lock_fd
    _instance_lock_fd = fd


def readiness() -> dict:
    """只答活着与指针文件健康度；绝不含凭据。"""
    try:
        pointer = backend_pointer()
        backend_ok, backend_error = True, ""
    except ValueError as exc:
        pointer, backend_ok, backend_error = None, False, str(exc)[:200]
    present = _backend_file().is_file()
    if present and pointer is None and backend_ok:
        backend_ok, backend_error = False, "线上选择文件缺失"
    try:
        image = resolve_image_id()
    except Exception:
        image = None
    return {
        "ready": True,
        "synthetic_prepare_allowed": _synthetic_context(),
        "active_backend_relpath": settings.BACKEND_RELPATH,
        "active_backend_ok": bool(present and backend_ok and pointer),
        "active_backend_error": backend_error or ("" if present else "线上选择文件缺失"),
        "scorer_image_id": image,
        "docker": image is not None,
    }


def recover() -> None:
    """重启只核对现场：starting 记录与自管容器对齐，绝不自动拉起。"""
    for record in list_candidates():
        state = record.get("state")
        if state not in ("starting", "stopping", "ready", "published"):
            continue
        container = _container_for(record["candidate_id"], record.get("model_id"),
                                   record.get("container_id"))
        with _lock:
            latest = load_candidate(record["candidate_id"]) or record
            if latest["state"] == "starting" and container is None:
                latest["state"] = "failed"
                latest["error"] = "worker 重启前未完成启动"
                _save_candidate(latest)
            elif latest["state"] == "stopping":
                # 容器仍在运行绝不假装已停；确认消失才算停止
                if container is None:
                    latest["state"] = "stopped"
                    _save_candidate(latest)
            elif latest["state"] in ("ready", "published"):
                if container is not None:
                    try:
                        container.reload()
                    except Exception:
                        container = None
                if container is None or container.status in ("exited", "dead"):
                    if latest["state"] == "ready":
                        latest["state"] = "failed"
                        latest["error"] = "候选服务已消失"
                        _save_candidate(latest)


def shutdown() -> None:
    global _instance_lock_fd, _shutdown_flag
    with _lock:
        _shutdown_flag = True
        fd, _instance_lock_fd = _instance_lock_fd, None
    if fd is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        except OSError:
            pass
