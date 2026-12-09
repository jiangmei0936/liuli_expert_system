"""训练任务元数据域：Web 只做登记、冻结、透传与回收，不做任何数值计算。

与 worker 的分工：worker 以子进程跑 runner；Web 先把冻结的 TrainingJobSpec
与审计落库（state=submitting），再在网络层提交。所有网络调用与产物校验
都在数据库事务外；succeeded 时用 contracts.training_artifacts.validate_completed
校验回执（同样在大事务外），再把不可变模型记录写进档案。

关键竞态规则：
- create/sync/cancel 观察到的远端记录走同一条 _apply_remote 应用逻辑；
- worker 受理前的取消先在 worker 侧固化“取消墓碑”（cancel 带完整 spec），
  只有收到 spec/id 匹配的 cancelled 回执本地才落终态；worker 不可达保持
  cancelling，绝不假装取消完成；
- 远端报告 succeeded 但缺完整回执（短记录）时绝不先把成功落库：
  拉取完整详情→校验产物→登记后才算 succeeded；
- 本地终态一律不被晚到的活动态覆盖（terminal 不降级）；
- 没有自动触发、没有模型切换、没有删除。
"""

from __future__ import annotations

import json
from pathlib import Path

from app import db
from app.common.redact import scrub
from app.config import DATA_DIR
from app.training import catalog, trainer_client
from app.training.storage import audit, encode, identifier, init_schema, timestamp
from contracts.training_artifacts import read_saved_report, validate_completed
from contracts.training_recipe import MODEL_FAMILY, TrainingJobSpec, TrainingRecipe

BASELINE_MODEL_ID = "baseline-siglip2"
ACTIVE_STATES = ("submitting", "queued", "running", "submission_unknown", "cancelling")
TERMINAL_STATES = ("submission_failed", "succeeded", "failed", "cancelled", "interrupted")
JOB_STATES = ACTIVE_STATES + TERMINAL_STATES
# worker 侧仍在活动的状态：本地有取消意图时要立刻补刀
_REMOTE_ACTIVE = ("queued", "running", "cancelling")
_KEEP = object()  # _note 的 error 哨兵：不改动现有错误字段


def _connection():
    init_schema()
    return db.db_session()


def _row(connection, job_id: str):
    return connection.execute(
        "SELECT * FROM training_jobs WHERE id=?", (job_id,)).fetchone()


def _update(connection, job_id: str, **fields) -> None:
    fields["updated_at"] = timestamp()
    columns = ", ".join(f"{key}=?" for key in fields)
    connection.execute(
        f"UPDATE training_jobs SET {columns} WHERE id=?",
        (*fields.values(), job_id),
    )


def _spec_of(row) -> TrainingJobSpec:
    return TrainingJobSpec.model_validate(json.loads(row["spec_json"]))


def _to_dict(row) -> dict:
    result = {key: row[key] for key in row.keys() if key not in ("spec_json", "result_json")}
    result["spec"] = json.loads(row["spec_json"])
    result["result"] = json.loads(row["result_json"]) if row["result_json"] else None
    result["cancel_requested"] = bool(result.get("cancel_requested"))
    return result


def _snapshot(job_id: str):
    init_schema()
    with db.db_session() as connection:
        row = _row(connection, job_id)
        return dict(row) if row is not None else None


def _initial_model(model_id: str) -> dict:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute(
            "SELECT id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,state,deleted_at "
            "FROM training_models WHERE id=?", (model_id,)).fetchone()
    if row is None or row["deleted_at"] or row["state"] in ("deleting", "deleted"):
        raise LookupError("初始模型不存在或已删除")
    if row["id"] != BASELINE_MODEL_ID and row["family"] != MODEL_FAMILY:
        raise ValueError("初始模型只允许基线或本训练家族，不允许引用在线评分服务")
    return dict(row)


def create(dataset_id: str, initial_model_id: str, mode: str,
           recipe_payload: dict, actor_id: str) -> dict:
    """手动创建任务：先冻结落库（submitting），再网络提交——数据库写入
    失败则根本不会发起远端调用；远端受理失败也不会留下"幽灵任务"。"""
    if mode not in ("train", "evaluate"):
        raise ValueError("任务类型必须是 train 或 evaluate")
    dataset = catalog.get_dataset(dataset_id)
    if dataset is None:
        raise LookupError("数据集不存在")
    if dataset.get("state") != "published":
        raise ValueError("只能使用已发布的数据版本")
    model = _initial_model(initial_model_id)
    spec = TrainingJobSpec(
        id=identifier("train"), mode=mode,
        dataset={"id": dataset["id"], "manifest_relpath": dataset["manifest_relpath"],
                 "manifest_sha256": dataset["manifest_sha256"]},
        initial_model={"id": model["id"], "bundle_relpath": model["bundle_relpath"],
                       "checkpoint_sha256": model["checkpoint_sha256"]},
        recipe=TrainingRecipe.model_validate(recipe_payload or {}),
    )
    with _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        # TOCTOU 守护：冻结与落库之间模型可能进入删除流程，事务内重读
        fresh = connection.execute(
            "SELECT state,deleted_at FROM training_models WHERE id=?",
            (model["id"],)).fetchone()
        if fresh is not None and (fresh["deleted_at"] or fresh["state"] in
                                  ("deleting", "deletion_failed", "deleted")):
            raise LookupError("初始模型正在删除，不能用于新任务")
        connection.execute(
            "INSERT INTO training_jobs "
            "(id,state,mode,dataset_id,initial_model_id,spec_json,cancel_requested,"
            "created_by,created_at,updated_at) VALUES (?,?,?,?,?,?,0,?,?,?)",
            (spec.id, "submitting", mode, dataset["id"], model["id"],
             encode(spec.model_dump()), actor_id, timestamp(), timestamp()),
        )
        audit(connection, "job.create", spec.id, actor_id, {
            "dataset_id": dataset["id"], "initial_model_id": model["id"], "mode": mode,
        })
    # ── 网络调用在事务外：远端可能已受理，结果另行持久化 ──
    state, error, remote = "submission_unknown", None, None
    try:
        remote = trainer_client.submit(spec.model_dump())["job"]
    except trainer_client.WorkerRejected as exc:
        # 确定性拒绝：任务没有被远端接受，无需原地确认
        state, error = "submission_failed", str(exc)[:400]
    except trainer_client.SubmissionUnknown as exc:
        # 结果未知：同一 id 原地确认，绝不自动再造第二个任务
        error = str(exc)[:400]
    if remote is not None and remote.get("spec") != spec.model_dump():
        # 受理回执与冻结 spec 不一致：不采纳，按未知处理原地确认
        state, error, remote = "submission_unknown", "worker 受理回执与冻结规格不一致", None
    if remote is not None:
        state = remote.get("state") or "queued"
    with _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _row(connection, spec.id)
        if remote is None and row["state"] not in TERMINAL_STATES:
            # 终态（例如网络等待期间已被本地终态化）不被回写覆盖
            _update(connection, spec.id, state=state, error=error)
        audit(connection, "job.submit", spec.id, actor_id, {"state": state})
    if remote is not None:
        snapshot = _snapshot(spec.id)
        payload = _apply_remote(spec.id, remote, spec, snapshot)
        return {"job": payload, "error": error}
    if state == "submission_unknown":
        # 立刻按同一 id 原地确认一次；不可达则保持 submission_unknown
        payload = sync(spec.id)
        return {"job": payload, "error": error}
    with db.db_session() as connection:
        return {"job": _to_dict(_row(connection, spec.id)), "error": error}


def _register(connection, row, fields: dict) -> None:
    """已校验产物字段 → 一次性登记模型；重复登记幂等跳过。

    fields 必须来自事务外已完成的 validate_completed；此处不再读文件/算哈希。
    """
    cursor = connection.execute(
        "INSERT OR IGNORE INTO training_models "
        "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,protected,state,metadata_json,created_at) "
        "VALUES (?,?,?,?,?,?,0,'evaluated',?,?)",
        (fields["id"], f"训练产物 {row['id']}", fields["family"],
         fields["checkpoint_relpath"], fields["checkpoint_sha256"],
         fields["bundle_relpath"], encode(fields["metadata"]), timestamp()),
    )
    if cursor.rowcount:
        audit(connection, "model.register", fields["id"], row["created_by"], {
            "job_id": row["id"], "dataset_id": fields["metadata"].get("dataset_id"),
            "checkpoint_sha256": fields["checkpoint_sha256"],
        })
    _update(connection, row["id"], model_id=fields["id"])


def _apply_remote(job_id: str, remote: dict, spec: TrainingJobSpec,
                  snapshot: dict) -> dict:
    """把一条结构已校验的远端记录合并进本地行；返回最新本地记录。

    调用前 remote 已过 _require_job（id/状态合法）；此处做域级 spec
    一致性核对、取消补刀、succeeded 短回执补全与产物登记。
    """
    if _settled(snapshot):
        return _payload_of(snapshot)
    # 1) 远端回执必须与冻结 spec 完全一致才采纳，防止错挂/错投
    if remote.get("spec") != spec.model_dump():
        return _note(job_id, state="submission_unknown",
                     error="worker 返回的任务与冻结规格不一致")
    # 2) 本地有持久化取消意图且远端仍活动 → 带冻结 spec 同 id 补刀
    if snapshot.get("cancel_requested") and remote.get("state") in _REMOTE_ACTIVE:
        try:
            cancelled = trainer_client.cancel(job_id, spec.model_dump())["job"]
            if cancelled.get("spec") == spec.model_dump():
                remote = cancelled
        except (trainer_client.TrainerUnreachable, LookupError):
            pass  # 意图已持久化，下一轮同步继续补刀
    state = remote.get("state") or snapshot["state"]
    result = remote.get("result")
    # 3) succeeded 短回执（cancel 响应不带 result）：先补全再落库，
    #    绝不"先标成功再永远收不到产物"
    if state == "succeeded" and not result and not snapshot.get("model_id"):
        try:
            full = trainer_client.job(job_id)["job"]
            if full.get("spec") == spec.model_dump():
                remote, state, result = full, full.get("state"), full.get("result")
        except (trainer_client.TrainerUnreachable, LookupError):
            pass
    if state == "succeeded" and result:
        if snapshot.get("model_id"):
            # 已登记过：只把终态与回执落库（幂等）
            return _note(job_id, state="succeeded", error=None,
                         result=result, remote=remote)
        # 4) 产物校验（含文件哈希）在事务外，避免长时间持有数据库写锁
        try:
            fields = validate_completed(DATA_DIR, spec, result)
        except Exception as exc:
            return _note(job_id, state="failed",
                         error=f"产物校验失败：{scrub(str(exc))}"[:400])
        with _connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = _row(connection, job_id)
            if _settled(row):
                return _to_dict(row)
            if not row["model_id"]:
                _register(connection, row, fields)
            _update(connection, job_id, state="succeeded",
                    result_json=encode(result), error=None)
            payload = _to_dict(_row(connection, job_id))
        payload["progress"] = remote.get("progress")
        return payload
    if state == "succeeded" and not result:
        # worker 权威状态是成功但回执缺失：保持本地活动态，等下一轮补全，
        # 不落 succeeded（否则 detail 终态短路，永远漏登记）
        return _note(job_id, error=None, remote=remote)
    # 5) 普通状态迁移：采纳远端权威状态；成功应用后清掉过期的暂态错误
    return _note(job_id, state=state,
                 error=scrub(str(remote["error"]))[:400] if remote.get("error") else None,
                 result=result, remote=remote)


def _remote_missing(job_id: str, snapshot: dict, spec: TrainingJobSpec) -> dict:
    """worker GET 404：受理前/丢失场景。

    本地有取消意图时先尝试带 spec 的取消墓碑——只有收到匹配 spec/id 的
    cancelled 回执才落本地终态；worker 不可达保持 cancelling。
    """
    if snapshot.get("cancel_requested"):
        try:
            tombstone = trainer_client.cancel(job_id, spec.model_dump())["job"]
        except LookupError:
            # 带 spec 仍 404：契约外异常，按不可达处理
            return _note(job_id, state="cancelling")
        except trainer_client.WorkerRejected as exc:
            return _note(job_id, state="cancelling",
                         error=f"worker 拒绝了取消：{exc}"[:400])
        except trainer_client.TrainerUnreachable:
            return _note(job_id, state="cancelling")
        if tombstone.get("spec") == spec.model_dump():
            return _apply_remote(job_id, tombstone, spec, snapshot)
        return _note(job_id, state="cancelling",
                     error="worker 取消回执与冻结规格不一致")
    if snapshot["state"] == "submission_unknown":
        return _note(job_id)
    return _note(job_id, state="submission_unknown",
                 error="worker 未登记该任务；可人工重试，系统不会自动新建")


def sync(job_id: str) -> dict | None:
    """向 worker 原地同步同一 id 的最新状态；网络与产物校验都在事务外。"""
    snapshot = _snapshot(job_id)
    if snapshot is None:
        return None
    # 终态短路唯一例外：succeeded 但 model 未登记——必须继续同步补产物
    if snapshot["state"] in TERMINAL_STATES and not (
            snapshot["state"] == "succeeded" and not snapshot["model_id"]):
        return _payload_of(snapshot)
    spec = TrainingJobSpec.model_validate(json.loads(snapshot["spec_json"]))
    try:
        remote = trainer_client.job(job_id)["job"]
    except LookupError:
        return _remote_missing(job_id, snapshot, spec)
    except trainer_client.WorkerRejected as exc:
        # 鉴权失败/远端拒绝也是确定性错误：记 error，不改状态，不 500
        return _note(job_id, error=f"worker 拒绝了状态查询：{exc}"[:400])
    except trainer_client.TrainerUnreachable as exc:
        if snapshot["state"] == "submission_unknown":
            return _note(job_id)
        return _note(job_id, error=f"worker 暂不可达：{exc}"[:400])
    return _apply_remote(job_id, remote, spec, snapshot)


def _payload_of(snapshot: dict) -> dict:
    payload = {key: value for key, value in snapshot.items()
               if key not in ("spec_json", "result_json")}
    payload["spec"] = json.loads(snapshot["spec_json"])
    payload["result"] = json.loads(snapshot["result_json"]) if snapshot["result_json"] else None
    payload["cancel_requested"] = bool(payload.get("cancel_requested"))
    return payload


def _settled(row) -> bool:
    return row["state"] in TERMINAL_STATES and (
        row["state"] != "succeeded" or bool(row["model_id"])
    )


def _note(job_id: str, *, state: str | None = None, error=_KEEP,
          result=None, remote=None):
    """短事务合并写入：终态行（succeeded+model 除外允许补产物字段外）
    一律不改状态；返回最新记录，瞬态 progress 不入库。"""
    with _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _row(connection, job_id)
        if row is None:
            return None
        fields = {}
        if not _settled(row):
            if state is not None:
                fields["state"] = state
            elif row["state"] == "succeeded" and not row["model_id"]:
                fields["state"] = "cancelling" if row["cancel_requested"] else "running"
            if error is not _KEEP:
                fields["error"] = error
            if result is not None:
                fields["result_json"] = encode(result)
                if result.get("error"):
                    fields["error"] = scrub(str(result["error"]))[:400]
        if fields:
            _update(connection, job_id, **fields)
        payload = _to_dict(_row(connection, job_id))
    if remote is not None:
        payload["progress"] = remote.get("progress")
    return payload


def list_jobs() -> list[dict]:
    init_schema()
    with db.db_session() as connection:
        rows = connection.execute(
            "SELECT * FROM training_jobs ORDER BY created_at DESC LIMIT 200").fetchall()
    return [_to_dict(row) for row in rows]


def detail(job_id: str) -> dict | None:
    snapshot = _snapshot(job_id)
    if snapshot is None:
        return None
    if snapshot["state"] in ACTIVE_STATES or (
            snapshot["state"] == "succeeded" and not snapshot["model_id"]):
        return sync(job_id)
    return _payload_of(snapshot)


def cancel(job_id: str, actor_id: str) -> dict | None:
    """取消意图先落库：即使 worker 暂不可达/任务尚未被远端接受，
    意图也持久化；远端一旦出现由 _apply_remote 立刻同 id 补刀。
    worker 不可达保持 cancelling，绝不假装取消完成。"""
    snapshot = _snapshot(job_id)
    if snapshot is None:
        return None
    if snapshot["state"] in TERMINAL_STATES and not (
            snapshot["state"] == "succeeded" and not snapshot["model_id"]):
        return _payload_of(snapshot)
    spec = TrainingJobSpec.model_validate(json.loads(snapshot["spec_json"]))
    with _connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = _row(connection, job_id)
        if row["state"] not in TERMINAL_STATES:
            _update(connection, job_id, cancel_requested=1)
        audit(connection, "job.cancel_request", job_id, actor_id, {})
    try:
        remote = trainer_client.cancel(job_id, spec.model_dump())["job"]
    except LookupError:
        remote = None
    except trainer_client.WorkerRejected as exc:
        payload = _note(job_id, state="cancelling",
                        error=f"worker 拒绝了取消：{exc}"[:400])
        return payload
    except trainer_client.TrainerUnreachable:
        return _note(job_id, state="cancelling")
    with _connection() as connection:
        audit(connection, "job.cancel", job_id, actor_id,
              {"state": remote.get("state") if remote else None})
    if remote is None:
        return _note(job_id, state="cancelling")
    snapshot = _snapshot(job_id) or snapshot
    return _apply_remote(job_id, remote, spec, snapshot)


def log(job_id: str) -> dict | None:
    init_schema()
    with db.db_session() as connection:
        if _row(connection, job_id) is None:
            return None
    return trainer_client.logs(job_id)


def report(job_id: str) -> dict | None:
    """只读取已落盘且校验通过的报告；绝不现场重算指标。

    只对已成功并登记的 job 开放：回执必须来自已存的 result_json，
    read_saved_report 校验报告 SHA 与冻结身份，篡改抛 ValueError（路由层映射 409）。
    """
    init_schema()
    with db.db_session() as connection:
        row = _row(connection, job_id)
    if row is None:
        return None
    if row["state"] != "succeeded" or not row["model_id"]:
        raise LookupError("报告尚未生成")
    result = json.loads(row["result_json"])
    return read_saved_report(DATA_DIR, _spec_of(row), result)


def trainer_status() -> dict:
    try:
        trainer_client.ready()
        return {"reachable": True}
    except trainer_client.TrainerUnreachable as exc:
        return {"reachable": False, "error": scrub(str(exc))[:200]}
