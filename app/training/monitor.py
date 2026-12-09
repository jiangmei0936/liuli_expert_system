"""The alert is a cumulative teacher-verdict reminder, never a training trigger."""

from __future__ import annotations

import json

from app import db
from app.config import DATA_DIR
from app.training import deployments
from app.training.storage import audit, encode, identifier, init_schema, timestamp
from contracts.feedback import cumulative_feedback


def observe(connection, current: dict | None = None) -> dict | None:
    """Called inside a feedback transaction so a short-lived crossing is retained."""
    if current is None:
        row = connection.execute("SELECT * FROM training_deployments WHERE state='active'").fetchone()
        current = dict(row) if row else None
    if current is None:
        return None
    rows = connection.execute(
        "SELECT f.seq,f.user_id,f.item_id,f.score_verdict,f.created_at,p.deployment_id,p.model_id,"
        "p.model_version,p.input_sha256,p.input_relpath,p.created_at AS predicted_at,t.relpath AS training_relpath,"
        "a.state AS adjudication_state FROM training_feedback f "
        "JOIN training_predictions p ON p.id=f.prediction_id "
        "LEFT JOIN training_assets t ON t.sha256=p.input_sha256 "
        "LEFT JOIN training_adjudications a ON a.seq=("
        "SELECT MAX(a2.seq) FROM training_adjudications a2 WHERE a2.feedback_id=f.id) "
        "WHERE p.deployment_id=?", (current["id"],),
    ).fetchall()
    effective = []
    root = DATA_DIR.resolve()
    for row in rows:
        paths = [(DATA_DIR / path).resolve() for path in (row["input_relpath"], row["training_relpath"]) if path]
        if any(path.is_relative_to(root) and path.is_file() for path in paths):
            effective.append(dict(row))
    statistics = cumulative_feedback(effective, current)
    prior = connection.execute(
        "SELECT is_alert FROM training_monitor_state WHERE deployment_id=?", (current["id"],),
    ).fetchone()
    is_alert = statistics["status"] == "alert"
    if is_alert and not (prior and prior["is_alert"]):
        connection.execute(
            "INSERT INTO training_reminders (id,deployment_id,snapshot_json,created_at) VALUES (?,?,?,?)",
            (identifier("reminder"), current["id"], encode(statistics), timestamp()),
        )
    connection.execute(
        "INSERT INTO training_monitor_state (deployment_id,is_alert) VALUES (?,?) "
        "ON CONFLICT(deployment_id) DO UPDATE SET is_alert=excluded.is_alert",
        (current["id"], int(is_alert)),
    )
    return statistics


def snapshot() -> dict:
    init_schema()
    current = deployments.active()
    if current is None:
        return {"deployment": None, "statistics": None, "reminders": [], "message": "尚未登记线上部署来源"}
    with db.db_session() as connection:
        statistics = observe(connection, current)
        reminders = [
            {**dict(row), "snapshot": json.loads(row["snapshot_json"])}
            for row in connection.execute(
                "SELECT * FROM training_reminders WHERE deployment_id=? ORDER BY created_at DESC",
                (current["id"],),
            ).fetchall()
        ]
        unknown = connection.execute(
            "SELECT COUNT(*) FROM training_feedback f LEFT JOIN training_predictions p ON p.id=f.prediction_id "
            "WHERE p.deployment_id IS NULL AND NOT EXISTS (SELECT 1 FROM training_feedback f2 "
            "WHERE f2.review_id=f.review_id AND f2.seq>f.seq)"
        ).fetchone()[0]
    return {
        "deployment": current, "statistics": statistics, "reminders": reminders,
        "unknown_source_reviews": unknown, "timezone": "UTC",
        "message": "达到 100 张且不认同率达到 40% 时仅提醒，不自动训练或替换模型",
    }


def acknowledge(reminder_id: str, actor_id: str) -> None:
    init_schema()
    with db.db_session() as connection:
        updated = connection.execute(
            "UPDATE training_reminders SET acknowledged_at=COALESCE(acknowledged_at,?),"
            "acknowledged_by=COALESCE(acknowledged_by,?) WHERE id=?",
            (timestamp(), actor_id, reminder_id),
        ).rowcount
        if updated != 1:
            raise LookupError("提醒记录不存在")
        audit(connection, "reminder.acknowledge", reminder_id, actor_id, {})
