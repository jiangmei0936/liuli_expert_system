"""模型生命周期域：候选准备/管理员试评/发布/回滚/删除的 Web 侧编排。

边界：本模块只做持久化编排与守卫，不触 Docker、不猜远端状态；controller
负责容器生命周期，publication 负责部署窗口与共享指针。所有网络与哈希 IO
都发生在本地事务之外；事务内只读已冻结的事实。
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import Optional

import requests
from PIL import Image

from app import db
from app.common.redact import scrub
from app.config import DATA_DIR
from app.scoring import settings as scoring_settings
from app.scoring.bands import SIGLIP8_SCHEMA, review_ranges
from app.scoring.results import build_result
from app.training import controller_client, deployments, publication
from app.training.storage import audit, encode, identifier, init_schema, timestamp
from contracts.model_control import CandidateSpec
from contracts.scoring import ScoreEnvelope

CANDIDATE_ACTIVE = ("preparing", "starting", "ready", "stopping", "published")
CANDIDATE_TERMINAL = ("stopped", "failed")
JOB_TERMINAL = ("succeeded", "failed", "cancelled", "interrupted",
                "submission_failed")
_TRIAL_LIMIT = 20 * 1024 * 1024
_CONNECT_TIMEOUT = 5
_TRIAL_TIMEOUT = (_CONNECT_TIMEOUT, 120)


def _connection():
    init_schema()
    return db.db_session()


def _model(model_key: str) -> Optional[dict]:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute(
            "SELECT id,name,family,checkpoint_sha256,protected,state,"
            "metadata_json,deleted_at FROM training_models WHERE id=?",
            (model_key,)).fetchone()
    if row is None:
        return None
    return {**dict(row), "metadata": json.loads(row["metadata_json"])}


def _candidate_row(connection, candidate_id: str):
    return connection.execute(
        "SELECT c.*,m.state AS model_state,m.deleted_at AS model_deleted_at,"
        "m.metadata_json AS model_metadata_json "
        "FROM training_candidates c LEFT JOIN training_models m ON m.id=c.model_key "
        "WHERE c.id=?", (candidate_id,)).fetchone()


def _candidate_dict(row) -> dict:
    item = dict(row)
    item["spec"] = json.loads(item.pop("spec_json") or "{}")
    item["controller"] = json.loads(item.pop("controller_json") or "{}")
    metadata = json.loads(item.pop("model_metadata_json", None) or "{}")
    synthetic = metadata.get("synthetic_only")
    item["synthetic_only"] = synthetic if isinstance(synthetic, bool) else None
    return item


def _save_candidate_state(connection, candidate_id: str, *, state: str,
                          service_url=None, model_id=None, model_version=None,
                          controller=None, error=None) -> None:
    connection.execute(
        "UPDATE training_candidates SET state=?, service_url=COALESCE(?,service_url),"
        "model_id=COALESCE(?,model_id), model_version=COALESCE(?,model_version),"
        "controller_json=COALESCE(?,controller_json), error=?, updated_at=? WHERE id=?",
        (state, service_url, model_id, model_version,
         encode(controller) if controller is not None else None,
         error, timestamp(), candidate_id))


# ── 配置一致性：共享指针文件必须在同一控制目录 ──────────────────────────


def _backend_relpath() -> Optional[str]:
    try:
        return str(scoring_settings.backend_file().resolve().relative_to(DATA_DIR.resolve()))
    except ValueError:
        return None


def _controller_ready() -> dict:
    """拿 controller 就绪面；不可达/异常抛 ControllerUnreachable。"""
    payload = controller_client.ready()
    if not isinstance(payload, dict) or payload.get("ready") is not True:
        raise controller_client.ControllerUnreachable("model-control 未就绪")
    return payload


def _assert_backend_consistent() -> None:
    """发布/停止/删除前必须确认 Web 与 controller 看的是同一份选择文件。"""
    ready = _controller_ready()
    reported = ready.get("active_backend_relpath")
    own = _backend_relpath()
    if reported != own:
        raise ValueError(
            f"线上选择文件路径不一致（controller: {reported}，平台: {own}），"
            "请先将 SCORING_BACKEND_FILE 对齐为同一控制目录")
    if not ready.get("active_backend_ok"):
        raise ValueError(
            "线上选择文件缺失或损坏，禁止变更生命周期："
            f"{ready.get('active_backend_error') or '未知原因'}")


def _ready_payload(service_url: str) -> dict:
    """候选服务就绪回执原文（供 in_flight/身份等复核消费）。"""
    try:
        response = requests.get(
            f"{service_url.rstrip('/')}/v1/ready",
            headers={"Authorization": f"Bearer {scoring_settings.service_token()}"},
            timeout=(_CONNECT_TIMEOUT, 15), allow_redirects=False)
    except requests.RequestException as exc:
        raise ValueError(f"服务就绪复核不可达：{type(exc).__name__}")
    if response.status_code != 200:
        raise ValueError(f"服务就绪复核未通过（HTTP {response.status_code}）")
    try:
        payload = response.json()
    except ValueError:
        raise ValueError("服务就绪回执非 JSON")
    return payload


def _service_identity(service_url: str, expected_id: str,
                      expected_version: str) -> None:
    """就绪复核：只接受预期 id/version，其余一律拒绝。"""
    payload = _ready_payload(service_url)
    model = payload.get("model") if isinstance(payload, dict) else None
    if not (isinstance(model, dict) and payload.get("ready") is True
            and model.get("id") == expected_id
            and model.get("version") == expected_version):
        raise ValueError("服务就绪身份与登记不符，拒绝继续")


# ── 候选 ──────────────────────────────────────────────────────────────


def get_candidate(candidate_id: str) -> Optional[dict]:
    with _connection() as connection:
        row = _candidate_row(connection, candidate_id)
    return _candidate_dict(row) if row is not None else None


def _observe(record: dict) -> dict:
    """只读远端；持有发布锁的调用方不得在观测过程中触发变更 RPC。"""
    remote = controller_client.candidate(record["id"], expected=record["spec"])
    return controller_client.check_candidate(remote, record["spec"])


def _merge_observation(candidate_id: str, remote: dict) -> dict:
    with publication.operation_lock(), _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        latest = _candidate_row(connection, candidate_id)
        if latest is None:
            raise LookupError("候选不存在")
        current = _candidate_dict(latest)
        remote = controller_client.check_candidate(remote, current["spec"])
        state = remote["state"]
        if current["state"] in CANDIDATE_TERMINAL:
            return current
        if current["state"] == "stopping" and state != "stopped":
            state = "stopping"
        _save_candidate_state(
            connection, candidate_id, state=state,
            service_url=remote.get("service_url"),
            model_id=remote.get("model_id"),
            model_version=remote.get("model_version"),
            controller=remote, error=remote.get("error"))
        row = _candidate_row(connection, candidate_id)
    return _candidate_dict(row)


def _remember_error(candidate_id: str, exc: Exception) -> dict:
    with publication.operation_lock(), _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _candidate_row(connection, candidate_id)
        if row is None:
            raise LookupError("候选不存在")
        if row["state"] not in CANDIDATE_TERMINAL:
            connection.execute(
                "UPDATE training_candidates SET error=?,updated_at=? WHERE id=?",
                (scrub(str(exc))[:300], timestamp(), candidate_id))
        return _candidate_dict(_candidate_row(connection, candidate_id))


def _stop_rpc(record: dict) -> dict:
    """调用方不持发布锁；只收敛已经持久化的管理员停止意图。"""
    try:
        _assert_backend_consistent()
        remote = controller_client.stop(record["id"], spec=record["spec"])
        return _merge_observation(record["id"], remote)
    except (LookupError, ValueError, controller_client.ControllerUnreachable) as exc:
        return _remember_error(record["id"], exc)


def sync_candidate(candidate_id: str) -> dict:
    record = get_candidate(candidate_id)
    if record is None:
        raise LookupError("候选不存在")
    if record["state"] == "stopping":
        return _stop_rpc(record)
    if record["state"] in CANDIDATE_TERMINAL:
        return record
    try:
        return _merge_observation(candidate_id, _observe(record))
    except (LookupError, controller_client.ControllerUnreachable) as exc:
        return _remember_error(candidate_id, exc)


def _require_ready(candidate_id: str) -> dict:
    record = get_candidate(candidate_id)
    if record is None:
        raise LookupError("候选不存在")
    if record["state"] not in ("ready", "published"):
        raise ValueError("候选尚未就绪或正在停止")
    remote = _observe(record)
    latest = _merge_observation(candidate_id, remote)
    if (remote["state"] not in ("ready", "published")
            or latest["state"] not in ("ready", "published")):
        raise ValueError("候选就绪复核未通过")
    return latest


def _check_model(record: dict, *, deployable: bool = False) -> dict:
    model = _model(record["model_key"])
    if model is None or model["deleted_at"] or model["state"] != "evaluated":
        raise ValueError("模型已删除、处于删除流程或未完成固定策略评估")
    spec = record["spec"]
    metadata = model["metadata"]
    if (model["id"] != spec["model_id"]
            or model["checkpoint_sha256"] != spec["checkpoint_sha256"]
            or metadata.get("inference_version") != spec["inference_version"]):
        raise ValueError("模型档案与候选冻结身份不一致")
    if deployable and metadata.get("synthetic_only") is not False:
        raise ValueError("受管发布要求模型显式标记非合成，合成模型永远不能上线")
    return model


def prepare(model_key: str, actor_id: str) -> dict:
    """冻结 CandidateSpec 先落库（持锁短事务），放锁后 RPC，回锁合并。"""
    with publication.operation_lock():
        model = _model(model_key)
        if model is None or model["deleted_at"]:
            raise LookupError("模型不存在或已删除")
        if model["state"] != "evaluated":
            raise ValueError("只有完成固定策略评估的模型才能候选")
        metadata = model["metadata"] or {}
        inference_version = metadata.get("inference_version")
        if not inference_version:
            raise ValueError("模型缺少固定推理版本，不能候选")
        if metadata.get("synthetic_only"):
            if (not (DATA_DIR / ".liuli-synthetic-only").is_file()
                    or _controller_ready().get("synthetic_prepare_allowed") is not True):
                raise ValueError("合成模型只能在显式开启的合成验证环境候选")
        spec = CandidateSpec(
            candidate_id=identifier("candidate"),
            model_id=model["id"],
            checkpoint_sha256=model["checkpoint_sha256"],
            inference_version=inference_version,
        )
        init_schema()
        with db.db_session() as connection:
            connection.execute("BEGIN IMMEDIATE")
            # 同一事务内重读模型，防止删除在同一时刻已主张该模型
            fresh = connection.execute(
                "SELECT state,deleted_at,checkpoint_sha256,metadata_json "
                "FROM training_models WHERE id=?",
                (model_key,)).fetchone()
            if (fresh is None or fresh["deleted_at"]
                    or fresh["state"] != "evaluated"):
                raise ValueError("模型已删除或处于删除流程，不能候选")
            if (fresh["checkpoint_sha256"] != spec.checkpoint_sha256
                    or json.loads(fresh["metadata_json"]).get("inference_version")
                    != spec.inference_version):
                raise ValueError("模型档案已变化，请刷新后重试")
            row = connection.execute(
                "SELECT * FROM training_candidates WHERE model_key=? AND state IN "
                "('preparing','starting','ready','stopping','published')",
                (model_key,)).fetchone()
            created = row is None
            if created:
                connection.execute(
                    "INSERT INTO training_candidates "
                    "(id,model_key,state,spec_json,created_by,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (spec.candidate_id, model_key, "preparing",
                     encode(spec.model_dump()), actor_id, timestamp(), timestamp()))
                audit(connection, "candidate.prepare", spec.candidate_id, actor_id,
                      {"model_key": model_key})
                row = _candidate_row(connection, spec.candidate_id)
    record = _candidate_dict(row)
    if not created:
        if record["state"] != "preparing":
            return sync_candidate(record["id"])
        try:
            return _merge_observation(record["id"], _observe(record))
        except LookupError:
            # 管理员显式重试：确认远端暂未登记后，只能重放原始冻结 ID/规格。
            spec = CandidateSpec.model_validate(record["spec"])
        except controller_client.ControllerUnreachable as exc:
            return _remember_error(record["id"], exc)
    try:
        remote = controller_client.check_candidate(
            controller_client.prepare(spec.model_dump()), spec.model_dump())
    except controller_client.ControllerRejected as exc:
        with publication.operation_lock(), _connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = _candidate_row(connection, spec.candidate_id)
            if created and latest is not None and latest["state"] == "preparing":
                _save_candidate_state(connection, spec.candidate_id,
                                      state="failed", error=scrub(str(exc))[:300])
            elif latest is not None and latest["state"] not in CANDIDATE_TERMINAL:
                connection.execute(
                    "UPDATE training_candidates SET error=?,updated_at=? WHERE id=?",
                    (scrub(str(exc))[:300], timestamp(), spec.candidate_id))
        raise ValueError(str(exc))
    except controller_client.ControllerUnreachable as exc:
        _remember_error(spec.candidate_id, exc)
        raise
    return _merge_observation(spec.candidate_id, remote)


def _stop_blockers(connection, record: dict) -> list[str]:
    """停止守卫：当前线上/立即回滚目标/评分在途一律拒绝。"""
    blockers = []
    active = connection.execute(
        "SELECT service_url,model_key,provenance_json FROM training_deployments "
        "WHERE state='active'").fetchone()
    if active is not None:
        if (active["service_url"] == record.get("service_url")
                or (record.get("model_key")
                    and active["model_key"] == record["model_key"])):
            blockers.append("候选是/属于当前线上服务")
        else:
            provenance = json.loads(active["provenance_json"] or "{}")
            previous = provenance.get("previous_deployment_id")
            if previous:
                prior = connection.execute(
                    "SELECT service_url,model_key FROM training_deployments "
                    "WHERE id=?", (previous,)).fetchone()
                if prior is not None and (
                        prior["service_url"] == record.get("service_url")
                        or (record.get("model_key")
                            and prior["model_key"] == record["model_key"])):
                    blockers.append("候选是立即回滚目标服务")
    if connection.execute(
            "SELECT 1 FROM score_items WHERE status='scoring' LIMIT 1"
    ).fetchone() is not None:
        blockers.append("仍有评分在途，不能证明候选空闲")
    return blockers


def stop_candidate(candidate_id: str, actor_id: str) -> dict:
    with publication.operation_lock():
        _assert_backend_consistent()
        row = get_candidate(candidate_id)
        if row is None:
            raise LookupError("候选不存在")
        if row["state"] == "stopped":
            return row
        if row["state"] != "stopping":
            with _connection() as connection:
                connection.execute("BEGIN IMMEDIATE")
                blockers = _stop_blockers(connection, row)
                if blockers:
                    raise ValueError("；".join(blockers))
                _save_candidate_state(connection, candidate_id, state="stopping")
                audit(connection, "candidate.stop.begin", candidate_id,
                      actor_id, {})
        row = get_candidate(candidate_id)
    # 执行器在同一共享文件锁下复核指针与实时 in_flight；Web 不得持锁等待它。
    result = _stop_rpc(row)
    with _connection() as connection:
        audit(connection, "candidate.stop", candidate_id, actor_id,
              {"state": result["state"]})
    return result


# ── 管理员试评 ─────────────────────────────────────────────────────────


def trial(candidate_id: str, raw: bytes, filename: str, actor_id: str) -> dict:
    """整个试评与回执落库串行化，失败只留审计，不增加成功试评数。"""
    with publication.operation_lock():
        try:
            return _trial_locked(candidate_id, raw, filename, actor_id)
        except Exception as exc:
            with _connection() as connection:
                audit(connection, "candidate.trial.failed", candidate_id, actor_id,
                      {"error": scrub(str(exc))[:300]})
            raise


def _trial_locked(candidate_id: str, raw: bytes, filename: str, actor_id: str) -> dict:
    with publication.operation_lock():
        row = _require_ready(candidate_id)
        _check_model(row)
        if row["synthetic_only"] and (
                not (DATA_DIR / ".liuli-synthetic-only").is_file()
                or _controller_ready().get("synthetic_prepare_allowed") is not True):
            raise ValueError("合成候选只允许在显式隔离的合成验证环境试评")
        if not raw or len(raw) > _TRIAL_LIMIT:
            raise ValueError("试评图片为空或超过 20 MiB")

        try:
            with Image.open(io.BytesIO(raw)) as image:
                image.verify()
        except Exception:
            raise ValueError("无法识别的图片内容")
        service_url = row["service_url"]
        # 发图前新鲜就绪核对：身份不符立即停止，不出图
        spec = row["spec"]
        _service_identity(service_url, spec["model_id"], spec["inference_version"])
        try:
            response = requests.post(
                f"{service_url.rstrip('/')}/v1/score",
                files={"file": (filename or "trial", raw)},
                data={"user_id": f"admin-trial:{actor_id}"},
                headers={"Authorization": f"Bearer {scoring_settings.service_token()}"},
                timeout=_TRIAL_TIMEOUT, allow_redirects=False)
        except requests.RequestException as exc:
            raise ValueError(f"候选试评请求失败：{type(exc).__name__}")
        if response.status_code != 200:
            raise ValueError(f"候选试评失败（HTTP {response.status_code}）")
        try:
            envelope = ScoreEnvelope.model_validate(response.json())
        except ValueError as exc:
            raise ValueError("候选试评回执协议不符") from exc
        if envelope.result.get("success") is not True:
            raise ValueError("候选试评没有成功评分回执")
        if (envelope.model.id != spec.get("model_id")
                or envelope.model.version != spec.get("inference_version")):
            raise ValueError(
                "候选身份不符：期望 "
                f"{spec.get('model_id')}@{spec.get('inference_version')}，"
                f"实际 {envelope.model.id}@{envelope.model.version}")
        try:
            built = build_result("", envelope.result)
        except Exception as exc:
            raise ValueError(f"候选试评未成功评分：{scrub(str(exc))[:200]}")
        if built.status != "ready" or not built.score_label:
            raise ValueError("候选试评未产生真实评分（gated/空结果不计入）")
        data = envelope.result.get("data") if isinstance(envelope.result, dict) else {}
        metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        if metadata.get("score_band_schema") != "siglip2_8band_v1":
            raise ValueError("候选回执缺少 siglip2 八档分档版本")
        total = data.get("total_score") if isinstance(data.get("total_score"), dict) else {}
        if total.get("label") not in review_ranges(SIGLIP8_SCHEMA):
            raise ValueError("候选回执分档不在八档体系内")
        score = data.get("score")
        if (not isinstance(score, dict) or score.get("total") is not None
                or total.get("total") is not None):
            raise ValueError("八档候选不能把分档中点当作连续点分")
    input_sha = hashlib.sha256(raw).hexdigest()
    trial_row = {
        "id": identifier("trial"), "candidate_id": candidate_id,
        "model_key": row["model_key"], "input_sha256": input_sha,
        "result": {"model": envelope.model.model_dump(), "data": data},
        "created_by": actor_id, "created_at": timestamp(),
    }
    with _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "INSERT INTO training_model_trials "
            "(id,candidate_id,model_key,input_sha256,result_json,created_by,created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (trial_row["id"], candidate_id, row["model_key"], input_sha,
             encode(trial_row["result"]), actor_id, timestamp()))
        audit(connection, "candidate.trial", candidate_id, actor_id,
              {"input_sha256": input_sha})
    return trial_row


# ── 发布 / 回滚 ────────────────────────────────────────────────────────


def publish(candidate_id: str, confirm_model_id: str,
            expected_deployment_id: str, actor_id: str) -> dict:
    """至少一次成功管理员试评 + 就绪复核 + CAS，才允许 activate。"""
    with publication.operation_lock():
        _assert_backend_consistent()
        init_schema()
        with db.db_session() as connection:
            row = _candidate_row(connection, candidate_id)
            if row is None:
                raise LookupError("候选不存在")
            record = _candidate_dict(row)
            trial_exists = connection.execute(
                "SELECT 1 FROM training_model_trials WHERE candidate_id=? AND model_key=? "
                "LIMIT 1", (candidate_id, record["model_key"])).fetchone()
        _check_model(record, deployable=True)
        if record["state"] == "stopping":
            raise ValueError("候选正在停止，不能发布")
        if confirm_model_id != record["model_key"]:
            raise ValueError("确认模型 ID 与候选不一致")
        if record["state"] not in ("ready", "published"):
            raise ValueError(f"候选未就绪（当前 {record['state']}），不能发布")
        if trial_exists is None:
            raise ValueError("至少一次成功的管理员试评后才能发布")
        current = deployments.active()
        if current is None:
            raise ValueError("当前部署尚未登记：请先完成现有评分服务登记（live_bootstrap）")
        row = _require_ready(candidate_id)  # 只读远端，绝不在发布锁内发 stop RPC
        spec = row["spec"]
        _service_identity(row["service_url"], spec["model_id"], spec["inference_version"])
        return publication.activate(
            service_url=row["service_url"], model_id=spec["model_id"],
            model_version=spec["inference_version"], model_key=record["model_key"],
            expected_deployment_id=expected_deployment_id, actor_id=actor_id,
            reason="candidate publish", candidate_id=candidate_id)


def rollback(deployment_id: str, expected_deployment_id: str,
             confirm_model_id: str, actor_id: str) -> dict:
    """回滚到历史部署窗口的旧服务：生成全新 deployment，不沿用旧起点。"""
    with publication.operation_lock():
        _assert_backend_consistent()
        init_schema()
        with db.db_session() as connection:
            target = connection.execute(
                "SELECT * FROM training_deployments WHERE id=?",
                (deployment_id,)).fetchone()
        if target is None or target["state"] != "retired":
            raise LookupError("可回滚的历史部署不存在")
        if confirm_model_id != target["model_id"]:
            raise ValueError("确认模型 ID 与目标部署不一致")
        candidate_id = None
        if target["model_key"]:
            with db.db_session() as connection:
                cand = connection.execute(
                    "SELECT id FROM training_candidates WHERE model_key=? "
                    "AND service_url=? AND model_id=? AND model_version=? "
                    "ORDER BY created_at DESC LIMIT 1",
                    (target["model_key"], target["service_url"],
                     target["model_id"], target["model_version"])).fetchone()
            if cand is None:
                raise ValueError("回滚目标没有可核对的候选，请先重新准备该模型")
            record = get_candidate(cand["id"])
            _check_model(record, deployable=True)
            if record["state"] not in ("ready", "published"):
                raise ValueError("回滚目标候选已停止或失效")
            row = _require_ready(cand["id"])
            if (row["service_url"], row["model_id"], row["model_version"]) != (
                    target["service_url"], target["model_id"], target["model_version"]):
                raise ValueError("回滚目标服务与历史部署身份不一致")
            candidate_id = row["id"]
        _service_identity(target["service_url"], target["model_id"],
                          target["model_version"])
        return publication.activate(
            service_url=target["service_url"], model_id=target["model_id"],
            model_version=target["model_version"], model_key=target["model_key"],
            expected_deployment_id=expected_deployment_id, actor_id=actor_id,
            reason=f"rollback to {deployment_id}", candidate_id=candidate_id)


# ── 删除守卫 ───────────────────────────────────────────────────────────


def _delete_blockers(connection, model_key: str) -> list[str]:
    blockers = []
    active = connection.execute(
        "SELECT model_key,provenance_json FROM training_deployments WHERE state='active'"
    ).fetchone()
    if active is not None:
        if active["model_key"] == model_key:
            blockers.append("当前线上部署使用该模型")
        else:
            provenance = json.loads(active["provenance_json"] or "{}")
            previous = provenance.get("previous_deployment_id")
            if previous:
                prior = connection.execute(
                    "SELECT model_key FROM training_deployments WHERE id=?",
                    (previous,)).fetchone()
                if prior is not None and prior["model_key"] == model_key:
                    blockers.append("该模型是立即回滚目标")
    busy = connection.execute(
        "SELECT 1 FROM training_candidates WHERE model_key=? AND state IN "
        "('preparing','starting','ready','stopping','published') LIMIT 1",
        (model_key,)).fetchone()
    if busy is not None:
        blockers.append("仍有活动候选挂载该模型")
    placeholders = ",".join("?" for _ in JOB_TERMINAL)
    job = connection.execute(
        f"SELECT 1 FROM training_jobs WHERE initial_model_id=? AND state NOT IN "
        f"({placeholders}) LIMIT 1", (model_key, *JOB_TERMINAL)).fetchone()
    if job is not None:
        blockers.append("仍有未结束任务引用该模型作为初始模型")
    return blockers


def delete_plan_for(model_key: str) -> dict:
    model = _model(model_key)
    if model is None:
        raise LookupError("模型不存在")
    with _connection() as connection:
        blockers = _delete_blockers(connection, model_key)
    if model["protected"] or not model_key.startswith("model_"):
        blockers.insert(0, "基线、受保护或非受管模型不能删除")
    if model["deleted_at"]:
        blockers.insert(0, "模型权重已删除")
    frozen = model["metadata"].get("deletion_plan")
    if frozen:
        plan = dict(frozen)
    elif blockers:
        plan = {"model_id": model_key, "files": [], "plan_sha256": None}
    else:
        plan = controller_client.delete_plan(model_key)
    return {
        **plan, "eligible": not blockers, "blockers": blockers,
        "warnings": [
            "仅删除该轮 best.pt 和 last_state.pt；数据、教师反馈、模型档案和历史报告保留。",
            "删除不可恢复，之后不能再用该权重重新评估或复现本轮训练。",
        ],
    }


def _delete_error(model_key: str, plan_sha256: str, state: str,
                  error: str) -> None:
    with publication.operation_lock(), _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT state,metadata_json FROM training_models WHERE id=?",
            (model_key,)).fetchone()
        if row is None or row["state"] == "deleted":
            return
        metadata = json.loads(row["metadata_json"])
        if (metadata.get("deletion_plan") or {}).get("plan_sha256") != plan_sha256:
            return
        metadata["deletion_error"] = scrub(error)[:300]
        connection.execute(
            "UPDATE training_models SET state=?,metadata_json=? WHERE id=?",
            (state, encode(metadata), model_key))


def delete_model(model_key: str, confirm_model_id: str, plan_sha256: str,
                 actor_id: str) -> dict:
    """冻结确认计划后放锁调用执行器，再持锁核对回执；不能跨 RPC 持共享锁。"""
    if confirm_model_id != model_key:
        raise ValueError("确认模型 ID 不一致")
    model = _model(model_key)
    if model is None:
        raise LookupError("模型不存在")
    metadata = model["metadata"]
    if model["state"] == "deleted" or model["deleted_at"]:
        receipt = metadata.get("deletion_receipt")
        if receipt and receipt.get("plan_sha256") == plan_sha256:
            return receipt
        raise LookupError("模型已删除，没有匹配的删除回执")
    if model["protected"] or not model_key.startswith("model_"):
        raise ValueError("受保护/非受管模型不能经此删除")
    with _connection() as connection:
        blockers = _delete_blockers(connection, model_key)
    if blockers:
        raise ValueError("；".join(blockers))
    plan = metadata.get("deletion_plan")
    if not plan:
        plan = controller_client.delete_plan(model_key)
    if plan.get("plan_sha256") != plan_sha256 or plan.get("model_id") != model_key:
        raise ValueError("删除计划已变化，请重新查看计划并确认")

    with publication.operation_lock():
        _assert_backend_consistent()
        with _connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            fresh = connection.execute(
                "SELECT state,deleted_at,protected,metadata_json "
                "FROM training_models WHERE id=?",
                (model_key,)).fetchone()
            if fresh is None or fresh["deleted_at"] or fresh["state"] == "deleted":
                raise LookupError("模型已删除")
            if fresh["protected"] or not model_key.startswith("model_"):
                raise ValueError("受保护/非受管模型不能经此删除")
            blockers = _delete_blockers(connection, model_key)
            if blockers:
                raise ValueError("；".join(blockers))
            metadata = json.loads(fresh["metadata_json"])
            existing_plan = metadata.get("deletion_plan")
            if existing_plan and existing_plan.get("plan_sha256") != plan_sha256:
                raise ValueError("已有另一份删除意图，不能覆盖原始确认计划")
            metadata["deletion_plan"] = plan
            metadata.pop("deletion_error", None)
            connection.execute(
                "UPDATE training_models SET state='deleting',metadata_json=? WHERE id=?",
                (encode(metadata), model_key))
            audit(connection, "model.delete.begin", model_key, actor_id,
                  {"plan_sha256": plan_sha256})

    try:
        receipt = controller_client.delete(model_key, confirm_model_id, plan_sha256)
    except controller_client.ControllerRejected as exc:
        _delete_error(model_key, plan_sha256, "deletion_failed", str(exc))
        raise ValueError(str(exc)) from exc
    except (LookupError, controller_client.ControllerUnreachable) as exc:
        _delete_error(model_key, plan_sha256, "deleting", str(exc))
        raise ValueError("执行器删除结果未确认，保留原始计划，可用同一确认重试") from exc
    if (not isinstance(receipt, dict) or receipt.get("model_id") != model_key
            or receipt.get("plan_sha256") != plan_sha256
            or receipt.get("state") not in ("deleted", "deletion_failed")):
        _delete_error(model_key, plan_sha256, "deletion_failed", "删除回执身份或状态不符")
        raise ValueError("model-control 删除回执不符，保持 deletion_failed")
    with publication.operation_lock(), _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        fresh = connection.execute(
            "SELECT state,metadata_json FROM training_models WHERE id=?",
            (model_key,)).fetchone()
        if fresh is None:
            raise LookupError("模型档案缺失")
        metadata = json.loads(fresh["metadata_json"])
        if fresh["state"] == "deleted":
            return metadata["deletion_receipt"]
        if (metadata.get("deletion_plan") or {}).get("plan_sha256") != plan_sha256:
            raise ValueError("删除意图已变化，拒绝用旧回执覆盖")
        state = receipt["state"]
        metadata["deletion_receipt"] = receipt
        connection.execute(
            "UPDATE training_models SET state=?,metadata_json=?,"
            "deleted_at=CASE WHEN ?='deleted' THEN ? ELSE deleted_at END WHERE id=?",
            (state, encode(metadata), state, timestamp(), model_key))
        audit(connection, "model.delete", model_key, actor_id, receipt)
    if state != "deleted":
        raise ValueError("权重删除未完成，保留原始确认计划，可重试")
    return receipt


# ── 总览 ──────────────────────────────────────────────────────────────


def overview() -> dict:
    init_schema()
    with db.db_session() as connection:
        candidates = [
            _candidate_dict(row) for row in connection.execute(
                "SELECT c.*,m.state AS model_state,m.deleted_at AS model_deleted_at,"
                "m.metadata_json AS model_metadata_json FROM training_candidates c "
                "LEFT JOIN training_models m ON m.id=c.model_key "
                "ORDER BY c.created_at DESC LIMIT 50")]
        trials = {
            row["candidate_id"]: row["count"] for row in connection.execute(
                "SELECT candidate_id, COUNT(*) AS count FROM training_model_trials "
                "GROUP BY candidate_id")}
        for record in candidates:
            record["stop_blockers"] = _stop_blockers(connection, record)
            record["can_stop"] = (
                record["state"] != "stopped" and not record["stop_blockers"])
    controller = {
        "reachable": False, "backend_consistent": False,
        "synthetic_prepare_allowed": False,
    }
    try:
        ready = _controller_ready()
        own = _backend_relpath()
        controller = {
            "reachable": True,
            "synthetic_prepare_allowed": (
                DATA_DIR / ".liuli-synthetic-only").is_file()
            and ready.get("synthetic_prepare_allowed") is True,
            "backend_consistent": ready.get("active_backend_relpath") == own
            and bool(ready.get("active_backend_ok")),
            "active_backend_relpath": ready.get("active_backend_relpath"),
            "platform_backend_relpath": own,
            "active_backend_ok": ready.get("active_backend_ok"),
            "active_backend_error": ready.get("active_backend_error"),
            "docker": ready.get("docker"),
        }
    except controller_client.ControllerUnreachable as exc:
        controller["error"] = str(exc)[:200]
    current = deployments.active()
    for record in candidates:
        record["trial_count"] = trials.get(record["id"], 0)
        blockers = []
        if record["state"] not in ("ready", "published"):
            blockers.append("候选尚未就绪或正在停止")
        if record["model_state"] != "evaluated" or record["model_deleted_at"]:
            blockers.append("模型不可用")
        if record["synthetic_only"] is not False:
            blockers.append("合成或来源未确认的模型永远不能发布")
        if not record["trial_count"]:
            blockers.append("需要至少一次成功的管理员试评")
        if current is None:
            blockers.append("当前部署尚未登记")
        if record["error"]:
            blockers.append("候选状态未确认，请先同步")
        if not controller["backend_consistent"]:
            blockers.append("执行器不可达或线上选择文件配置不一致")
        record["publish_blockers"] = blockers
        record["can_publish"] = not blockers
    return {
        "controller": controller,
        "current": current,
        "history": deployments.history(),
        "candidates": candidates,
    }
