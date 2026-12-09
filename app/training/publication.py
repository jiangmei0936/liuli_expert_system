"""Manual activation journal; recovery reconciles metadata, never switches a model."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from contextlib import contextmanager

from app import db
from app.config import DATA_DIR
from app.scoring import endpoints, settings as scoring_settings
from app.training import deployments
from app.training.storage import audit, encode, identifier, init_schema, timestamp

_local_lock = threading.RLock()
_held = threading.local()


@contextmanager
def operation_lock():
    with _local_lock:
        if getattr(_held, "active", False):
            yield
            return
        path = DATA_DIR / "training/control/lifecycle.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            _held.active = True
            try:
                yield
            finally:
                _held.active = False
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _matches(endpoint, row):
    return (
        endpoint.service_url == row["service_url"]
        and endpoint.model_id == row["model_id"]
        and endpoint.model_version == row["model_version"]
    )


def _finish(key: str, actor_id: str):
    with db.db_session() as connection:
        connection.execute("BEGIN IMMEDIATE")
        target = connection.execute("SELECT * FROM training_deployments WHERE id=?", (key,)).fetchone()
        if target is None:
            raise ValueError("上线日志不存在")
        if target["state"] == "active":
            return
        if target["state"] != "prepared":
            raise ValueError("上线日志已终结，不能重放")
        provenance = json.loads(target["provenance_json"])
        current = connection.execute("SELECT id FROM training_deployments WHERE state='active'").fetchone()
        if (current["id"] if current else None) != provenance["previous_deployment_id"]:
            raise ValueError("线上版本已变化，不能覆盖另一轮发布")
        connection.execute(
            "UPDATE training_deployments SET state='retired',deactivated_at=? WHERE state='active'",
            (target["activated_at"],),
        )
        connection.execute("UPDATE training_deployments SET state='active' WHERE id=?", (key,))
        audit(connection, "deployment.activate", key, actor_id, provenance)


def reconcile() -> None:
    """A durable pointer is the authority after a crash between file and DB commit."""
    init_schema()
    with operation_lock():
        with db.db_session() as connection:
            pending = connection.execute(
                "SELECT * FROM training_deployments WHERE state='prepared' ORDER BY activated_at",
            ).fetchall()
        if not pending:
            return
        endpoint = endpoints.active_endpoint()  # Invalid config: fail closed, never repair by guessing.
        for row in pending:
            if endpoint.deployment_id == row["id"] and _matches(endpoint, row):
                _finish(row["id"], "publication_recovery")
            else:
                with db.db_session() as connection:
                    connection.execute(
                        "UPDATE training_deployments SET state='aborted' WHERE id=? AND state='prepared'",
                        (row["id"],),
                    )
                    audit(connection, "deployment.abort", row["id"], "publication_recovery", {
                        "reason": "durable endpoint does not select this prepared activation",
                    })


def activate(*, service_url: str, model_id: str, model_version: str, model_key: str | None,
             expected_deployment_id: str | None, actor_id: str, reason: str,
             candidate_id: str | None = None) -> dict:
    """Caller holds administrator authorization and candidate/trial eligibility checks."""
    normalized = endpoints.normalize_service_url(service_url)
    init_schema()
    with operation_lock():
        reconcile()
        previous = deployments.active()
        if (previous["id"] if previous else None) != expected_deployment_id:
            raise ValueError("当前部署已变化，请刷新后重新确认")
        old = endpoints.active_endpoint()
        if previous and not _matches(old, previous):
            raise ValueError("端点与部署档案不一致，拒绝重置累计观察窗口")
        ready = endpoints.fetch_readiness(normalized)
        if (ready.model.id, ready.model.version) != (model_id, model_version):
            raise ValueError("候选服务身份已变化，不能替换为未确认模型")
        if previous and (previous["service_url"], previous["model_id"], previous["model_version"]) == (
                normalized, model_id, model_version):
            return previous  # Repeated confirmation must not reset the cumulative window.
        key = identifier("deployment")
        instant = timestamp()
        provenance = {
            "source": "manual_activation", "reason": reason, "actor_id": actor_id,
            "candidate_id": candidate_id, "previous_deployment_id": previous["id"] if previous else None,
            "previous_endpoint": {
                "service_url": old.service_url, "model_id": old.model_id,
                "model_version": old.model_version, "deployment_id": old.deployment_id,
            },
        }
        if model_key:
            with db.db_session() as connection:
                model = connection.execute(
                    "SELECT state,deleted_at,metadata_json FROM training_models WHERE id=?", (model_key,),
                ).fetchone()
            if model is None or model["deleted_at"] or model["state"] != "evaluated":
                raise ValueError("模型权重不可用")
            if json.loads(model["metadata_json"]).get("synthetic_only"):
                raise ValueError("合成验证模型永远不能替换线上模型")
        with db.db_session() as connection:
            connection.execute(
                "INSERT INTO training_deployments "
                "(id,model_key,model_id,model_version,service_url,activated_at,state,provenance_json) "
                "VALUES (?,?,?,?,?,?,'prepared',?)",
                (key, model_key, model_id, model_version, normalized, instant, encode(provenance)),
            )
            audit(connection, "deployment.prepare", key, actor_id, provenance)
        path = scoring_settings.backend_file()
        old_bytes = path.read_bytes() if path.is_file() else None
        selected = endpoints.Endpoint(normalized, model_id, model_version, key)
        try:
            endpoints._write_active(selected)
            _finish(key, actor_id)
        except Exception:
            # Restore only our own pointer, never overwrite an intervening operator change.
            try:
                observed = endpoints.active_endpoint()
                if observed.deployment_id == key and _matches(observed, {
                    "service_url": normalized, "model_id": model_id, "model_version": model_version,
                }):
                    if old_bytes is None:
                        path.unlink()
                    else:
                        temporary = path.with_name(path.name + ".restore.tmp")
                        temporary.write_bytes(old_bytes)
                        os.replace(temporary, path)
            except Exception:
                raise RuntimeError("上线未完整提交且端点恢复未完成，需要管理员人工恢复；未自动切换其它模型")
            with db.db_session() as connection:
                connection.execute(
                    "UPDATE training_deployments SET state='aborted' WHERE id=? AND state='prepared'", (key,),
                )
            raise
        return deployments.active()
