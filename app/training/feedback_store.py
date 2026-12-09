"""Read projections retain teacher history separately from administrator decisions."""

from __future__ import annotations

import json

from app import db
from app.training.feedback_targets import dto
from app.training.storage import init_schema

_SELECT = """
SELECT f.*,p.deployment_id,p.model_id,p.model_version,
       COALESCE(NULLIF(p.input_sha256,''),adopted_asset.sha256) AS input_sha256,
       p.input_relpath,p.score_total AS prediction_score,p.score_label AS prediction_label,
       p.source_type AS prediction_source_type,
       p.created_at AS predicted_at,s.relpath AS current_relpath,s.art_type_cn AS review_category,
       u.username,a.state,a.reason AS admin_reason,a.sample_id,a.annotation_id AS adopted_annotation_id,
       COALESCE(predicted_asset.relpath,adopted_asset.relpath) AS training_relpath
FROM training_feedback f
LEFT JOIN training_predictions p ON p.id=f.prediction_id
LEFT JOIN score_items s ON s.id=f.item_id
LEFT JOIN users u ON u.id=f.user_id
LEFT JOIN training_adjudications a ON a.seq=(
    SELECT MAX(a2.seq) FROM training_adjudications a2 WHERE a2.feedback_id=f.id
)
LEFT JOIN training_assets predicted_asset ON predicted_asset.sha256=p.input_sha256
LEFT JOIN training_samples adopted_sample ON adopted_sample.id=a.sample_id
LEFT JOIN training_assets adopted_asset ON adopted_asset.sha256=adopted_sample.asset_sha256
"""
_LATEST = """
NOT EXISTS (
    SELECT 1 FROM training_feedback f2
    LEFT JOIN training_predictions p2 ON p2.id=f2.prediction_id
    WHERE f2.item_id=f.item_id AND f2.user_id=f.user_id AND f2.seq>f.seq
          AND p2.deployment_id IS p.deployment_id
)
"""


def list_feedback(
    *, state: str | None = None, deployment_id: str | None = None, offset: int = 0, limit: int = 40,
) -> dict:
    init_schema()
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("分页范围无效")
    clauses, parameters = [_LATEST], []
    if state:
        if state == "pending":
            clauses.append("a.state IS NULL")
        elif state in ("accepted", "corrected", "excluded", "disputed"):
            clauses.append("a.state=?")
            parameters.append(state)
        else:
            raise ValueError("未知核实状态")
    if deployment_id:
        if deployment_id == "unknown":
            clauses.append("p.deployment_id IS NULL")
        else:
            clauses.append("p.deployment_id=?")
            parameters.append(deployment_id)
    query = _SELECT + " WHERE " + " AND ".join(clauses)
    with db.db_session() as connection:
        count = connection.execute("SELECT COUNT(*) FROM (" + query + ")", parameters).fetchone()[0]
        rows = connection.execute(
            query + " ORDER BY f.seq DESC LIMIT ? OFFSET ?", [*parameters, limit, offset],
        ).fetchall()
    return {"total": count, "items": [dto(row) for row in rows]}


def get_feedback(feedback_id: str) -> dict | None:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute(_SELECT + " WHERE f.id=?", (feedback_id,)).fetchone()
        if row is None:
            return None
        result = dto(row)
        result["revisions"] = [
            {**dict(record), "snapshot": json.loads(record["snapshot_json"])}
            for record in connection.execute(
                "SELECT * FROM training_feedback WHERE item_id=? AND user_id=? ORDER BY seq DESC",
                (row["item_id"], row["user_id"]),
            ).fetchall()
        ]
        result["adjudications"] = [
            dict(record) for record in connection.execute(
                "SELECT * FROM training_adjudications WHERE feedback_id=? ORDER BY seq DESC", (feedback_id,),
            ).fetchall()
        ]
        result["is_latest"] = connection.execute(
            "SELECT MAX(seq) FROM training_feedback WHERE item_id=? AND user_id=?",
            (row["item_id"], row["user_id"]),
        ).fetchone()[0] == row["seq"]
    return result
