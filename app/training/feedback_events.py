"""Append-only teacher revisions and explicit invalidation of their stale approvals."""

from __future__ import annotations

from app.training.monitor import observe
from app.training.storage import audit, encode, identifier, timestamp


def append(
    connection, review: dict, prediction: dict | None, *,
    source_key: str | None = None, created_at: str | None = None,
) -> str:
    review = dict(review)
    category = connection.execute(
        "SELECT art_type_cn FROM score_items WHERE id=?", (review["item_id"],),
    ).fetchone()
    review["review_category"] = category["art_type_cn"] if category else None
    review["review_category_origin"] = "legacy_current_item" if source_key else "review_time"
    key = identifier("feedback")
    connection.execute(
        "INSERT INTO training_feedback "
        "(id,source_key,review_id,item_id,user_id,prediction_id,score_verdict,snapshot_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (key, source_key or key, review["id"], review["item_id"], review["user_id"],
         prediction["id"] if prediction else None, review["score_verdict"], encode(review), created_at or timestamp()),
    )
    prior = connection.execute(
        "SELECT a.*,s.id AS affected_sample FROM training_adjudications j "
        "JOIN training_feedback f ON f.id=j.feedback_id "
        "JOIN training_samples s ON s.current_annotation_id=j.annotation_id "
        "JOIN training_annotations a ON a.id=s.current_annotation_id "
        "WHERE f.review_id=? AND j.state IN ('accepted','corrected')",
        (review["id"],),
    ).fetchall()
    for old in prior:
        annotation = identifier("ann")
        connection.execute(
            "INSERT INTO training_annotations "
            "(id,sample_id,revision,category,category_raw,label,label_id,point_score,soft_json,weight,"
            "label_type,quality_status,approval_status,reason,created_by,created_at) "
            "SELECT ?,sample_id,revision+1,category,category_raw,label,label_id,point_score,soft_json,weight,"
            "label_type,quality_status,'pending','教师修订了核实来源，等待重新核实','system',? "
            "FROM training_annotations WHERE id=?",
            (annotation, timestamp(), old["id"]),
        )
        connection.execute(
            "UPDATE training_samples SET current_annotation_id=? WHERE id=? AND current_annotation_id=?",
            (annotation, old["affected_sample"], old["id"]),
        )
        audit(connection, "annotation.source_revised", old["affected_sample"], "system", {
            "previous": old["id"], "current": annotation, "new_feedback": key,
        })
    if prediction and prediction.get("deployment_id"):
        observe(connection)
    return key
