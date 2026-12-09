"""Conservative legacy capture: model metadata is not proof of a deployment batch."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from app import db
from app.config import DATA_DIR
from app.training.feedback_events import append
from app.training.storage import encode, identifier, init_schema, timestamp


def legacy_time(value: str | None, offset: str) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            zone = datetime.fromisoformat("2000-01-01T00:00:00" + offset).tzinfo
            if zone is None:
                raise ValueError("历史时区必须显式指定")
            parsed = parsed.replace(tzinfo=zone)
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, TypeError):
        return None


def migrate_current(deployment: dict | None, legacy_offset: str = "+00:00") -> dict:
    """Capture only missing records; never invent a model/deployment for old reviews."""
    if legacy_time("2000-01-01T00:00:00", legacy_offset) is None:
        raise ValueError("历史时区偏移无效")
    init_schema()
    with db.db_session() as connection:
        items = connection.execute(
            "SELECT * FROM score_items WHERE status='ready' AND prediction_id IS NULL"
        ).fetchall()
    prepared = []
    for item in items:
        when = legacy_time(item["scored_at"], legacy_offset)
        if when is None:
            continue
        try:
            card = json.loads(item["ai_card_json"] or "{}")
        except ValueError:
            card = {}
        if not isinstance(card, dict):
            card = {}
        metadata = card.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
            card["metadata"] = metadata
        path = (DATA_DIR / item["relpath"]).resolve()
        digest = metadata.get("input_sha256") or ""
        if not digest and path.is_relative_to(DATA_DIR.resolve()) and path.is_file():
            with path.open("rb") as stream:
                hasher = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    hasher.update(block)
            digest = hasher.hexdigest()
        key = identifier("prediction")
        source_key = "legacy:" + hashlib.sha256(
            f"{item['id']}:{item['scored_at']}:{item['ai_card_json']}".encode()
        ).hexdigest()
        metadata["training_prediction_id"] = key
        # Old clients did not record deployment IDs. A matching weight hash/time
        # alone is insufficient to claim this exact activation period.
        known_deployment = None
        if deployment and metadata.get("scoring_deployment_id") == deployment["id"]:
            if (
                metadata.get("scoring_backend_id") == deployment["model_id"]
                and metadata.get("scoring_backend_version") == deployment["model_version"]
                and datetime.fromisoformat(when) >= datetime.fromisoformat(deployment["activated_at"].replace("Z", "+00:00"))
            ):
                known_deployment = deployment["id"]
        prepared.append((
            item, key, source_key, when, digest, known_deployment,
            metadata.get("scoring_backend_id"), metadata.get("scoring_backend_version"), encode(card),
        ))
    imported_predictions = imported_feedback = 0
    with db.db_session() as connection:
        for item, key, source_key, when, digest, linked, model_id, version, card in prepared:
            current = connection.execute(
                "SELECT prediction_id,scored_at,ai_card_json FROM score_items WHERE id=?", (item["id"],),
            ).fetchone()
            if current is None or current["prediction_id"] or current["scored_at"] != item["scored_at"] or current["ai_card_json"] != item["ai_card_json"]:
                continue
            connection.execute(
                "INSERT INTO training_predictions "
                "(id,item_id,source_key,deployment_id,model_id,model_version,input_sha256,input_relpath,"
                "score_total,score_label,label_schema,card_json,source_type,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, item["id"], source_key, linked, model_id, version, digest, item["relpath"],
                 item["ai_score_total"], item["ai_score_label"] or "", "legacy_review_bands_v1",
                 card, "reconstructed_current_card", when),
            )
            connection.execute(
                "UPDATE score_items SET prediction_id=?,ai_card_json=? WHERE id=?", (key, card, item["id"]),
            )
            imported_predictions += 1
        reviews = connection.execute(
            "SELECT r.*,p.id AS captured_prediction,p.score_total AS captured_total,"
            "p.score_label AS captured_label,p.created_at AS predicted_at "
            "FROM score_reviews r LEFT JOIN score_items s ON s.id=r.item_id "
            "LEFT JOIN training_predictions p ON p.id=s.prediction_id "
            "WHERE NOT EXISTS (SELECT 1 FROM training_feedback f WHERE f.review_id=r.id)"
        ).fetchall()
        for review in reviews:
            original_time = legacy_time(review["created_at"], legacy_offset)
            revised_time = legacy_time(review["updated_at"], legacy_offset)
            when = revised_time or original_time or timestamp()
            proven_prediction = None
            if (
                original_time and review["predicted_at"]
                and datetime.fromisoformat(original_time) >= datetime.fromisoformat(review["predicted_at"])
                and review["ai_score_total"] == review["captured_total"]
                and (review["ai_score_label"] or "") == review["captured_label"]
            ):
                proven_prediction = {"id": review["captured_prediction"]}
            snapshot = {
                key: review[key] for key in review.keys()
                if key not in ("captured_prediction", "captured_total", "captured_label", "predicted_at")
            }
            if not revised_time and not original_time:
                snapshot["legacy_time_status"] = "unknown_captured_at"
            append(connection, snapshot, proven_prediction, source_key=f"legacy-review:{review['id']}", created_at=when)
            imported_feedback += 1
    return {
        "predictions_imported": imported_predictions, "feedback_imported": imported_feedback,
        "legacy_timezone_offset": legacy_offset,
        "policy": "无部署批次证据的旧评审不归入当前部署提醒；仍可人工核实用于选样",
    }
