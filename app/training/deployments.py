"""Immutable model activation records; registering one never changes the scorer."""

from __future__ import annotations

import json
from datetime import datetime

from app import db
from app.training.storage import audit, encode, identifier, init_schema, timestamp


def _dto(row) -> dict | None:
    if row is None:
        return None
    result = dict(row)
    result["provenance"] = json.loads(result.pop("provenance_json"))
    return result


def active() -> dict | None:
    init_schema()
    with db.db_session() as connection:
        return _dto(connection.execute(
            "SELECT * FROM training_deployments WHERE state='active' ORDER BY activated_at DESC LIMIT 1"
        ).fetchone())


def history() -> list[dict]:
    init_schema()
    with db.db_session() as connection:
        rows = connection.execute(
            "SELECT * FROM training_deployments WHERE state IN ('active','retired') ORDER BY activated_at DESC",
        ).fetchall()
    return [_dto(row) for row in rows]


def request_context(endpoint) -> dict | None:
    key = getattr(endpoint, "deployment_id", None)
    if key:
        init_schema()
        with db.db_session() as connection:
            deployment = _dto(connection.execute(
                "SELECT * FROM training_deployments WHERE id=?", (key,),
            ).fetchone())
    else:
        deployment = active()
    if deployment is None or deployment["service_url"] != endpoint.service_url:
        return None
    if getattr(endpoint, "deployment_id", None) and endpoint.deployment_id != deployment["id"]:
        return None
    if endpoint.model_id and (
        endpoint.model_id != deployment["model_id"] or endpoint.model_version != deployment["model_version"]
    ):
        return None
    return deployment


def register_existing(
    *, model_id: str, model_version: str, service_url: str, activated_at: str,
    actor_id: str = "migration",
) -> dict:
    instant = datetime.fromisoformat(activated_at.replace("Z", "+00:00"))
    if instant.tzinfo is None or instant > datetime.now(instant.tzinfo):
        raise ValueError("部署激活时间必须包含时区且不能位于未来")
    init_schema()
    with db.db_session() as connection:
        previous = connection.execute("SELECT * FROM training_deployments WHERE state='active'").fetchone()
        if previous:
            if (previous["model_id"], previous["model_version"], previous["service_url"]) != (model_id, model_version, service_url):
                raise ValueError("已有其他活动部署；初始化不能替换线上模型")
            if datetime.fromisoformat(previous["activated_at"].replace("Z", "+00:00")) != instant:
                raise ValueError("初始激活时间已冻结；重新初始化不能修改观察窗口")
            return _dto(previous)
        key = identifier("deployment")
        connection.execute(
            "INSERT INTO training_deployments "
            "(id,model_id,model_version,service_url,activated_at,state,provenance_json) "
            "VALUES (?,?,?,?,?,'active',?)",
            (key, model_id, model_version, service_url, activated_at,
             encode({"source": "existing_service", "registered_at": timestamp()})),
        )
        audit(connection, "deployment.register_existing", key, actor_id, {
            "model_id": model_id, "model_version": model_version, "activated_at": activated_at,
        })
        row = connection.execute("SELECT * FROM training_deployments WHERE id=?", (key,)).fetchone()
    return _dto(row)
