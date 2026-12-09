"""Prediction snapshots participate in the same transaction as score_items updates."""

from __future__ import annotations

import hashlib
import json

from app.config import DATA_DIR
from app.training.storage import encode, identifier, timestamp


class StalePrediction(ValueError):
    pass


def record(connection, item_id: str, fields: dict) -> None:
    """Called before score_items UPDATE, with its connection already locked."""
    item = connection.execute("SELECT relpath FROM score_items WHERE id=?", (item_id,)).fetchone()
    if item is None:
        return
    card = json.loads(fields.get("ai_card_json") or "{}")
    if not isinstance(card, dict):
        card = {}
    metadata = card.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
        card["metadata"] = metadata
    digest = metadata.get("input_sha256")
    if not digest:
        path = DATA_DIR / item["relpath"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    key = identifier("prediction")
    metadata["training_prediction_id"] = key
    connection.execute(
        "INSERT INTO training_predictions "
        "(id,item_id,source_key,deployment_id,model_id,model_version,input_sha256,input_relpath,"
        "score_total,score_label,label_schema,card_json,source_type,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (key, item_id, key, metadata.get("scoring_deployment_id"),
         metadata.get("scoring_backend_id"), metadata.get("scoring_backend_version"), digest,
         item["relpath"], fields.get("ai_score_total"), fields.get("ai_score_label") or "",
         metadata.get("score_band_schema", "legacy_review_bands_v1"), encode(card),
         "direct_inference", timestamp()),
    )
    fields["prediction_id"] = key
    fields["ai_card_json"] = encode(card)


def for_review(connection, item_id: str, requested_id: str | None) -> dict | None:
    current = connection.execute("SELECT prediction_id FROM score_items WHERE id=?", (item_id,)).fetchone()
    current_id = current["prediction_id"] if current else None
    key = requested_id or current_id
    if not key:
        return None
    row = connection.execute(
        "SELECT * FROM training_predictions WHERE id=? AND item_id=?", (key, item_id),
    ).fetchone()
    if row is None:
        raise StalePrediction("AI 预测版本不存在，请刷新作品后重试")
    if not requested_id and row["model_id"] and row["model_version"]:
        raise StalePrediction("AI 预测已加入版本保护，请刷新作品后再提交")
    return dict(row)
