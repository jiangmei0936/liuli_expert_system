"""Commit a verified baseline atomically; filesystem preparation happens first."""

from __future__ import annotations

from app import db
from app.training.storage import audit, encode, init_schema, timestamp


def persist(bundle: dict, actor_id: str = "bootstrap") -> dict:
    init_schema()
    dataset, model = bundle["dataset"], bundle["model"]
    with db.db_session() as connection:
        existing = connection.execute(
            "SELECT manifest_sha256 FROM training_datasets WHERE id=?", (dataset["id"],),
        ).fetchone()
        if existing:
            current_model = connection.execute(
                "SELECT checkpoint_sha256 FROM training_models WHERE id=?", (model["id"],),
            ).fetchone()
            if existing[0] != dataset["manifest_sha256"] or not current_model or current_model[0] != model["checkpoint_sha256"]:
                raise ValueError("B0 已存在且内容不同，禁止覆盖")
            return {"dataset_id": dataset["id"], "idempotent": True}
        connection.executemany(
            "INSERT OR IGNORE INTO training_assets "
            "(sha256,relpath,byte_size,width,height,media_type) "
            "VALUES (:sha256,:relpath,:byte_size,:width,:height,:media_type)", bundle["assets"],
        )
        connection.executemany(
            "INSERT INTO training_samples "
            "(id,asset_sha256,source_ref,origin,source_group,raw_json,initial_split,current_annotation_id,created_at) "
            "VALUES (:id,:asset_sha256,:source_ref,:origin,:source_group,:raw_json,:initial_split,:annotation_id,:created_at)",
            [{**row, "raw_json": encode(row["raw"])} for row in bundle["samples"]],
        )
        connection.executemany(
            "INSERT INTO training_annotations "
            "(id,sample_id,revision,category,category_raw,label,label_id,point_score,soft_json,weight,"
            "label_type,quality_status,approval_status,reason,created_by,created_at) "
            "VALUES (:id,:sample_id,1,:category,:category_raw,:label,:label_id,:point_score,:soft_json,:weight,"
            ":label_type,:quality_status,'baseline','原始基线标签',:created_by,:created_at)",
            [{**row, "soft_json": encode(row["soft"]), "created_by": actor_id} for row in bundle["annotations"]],
        )
        connection.execute(
            "INSERT INTO training_datasets "
            "(id,name,parent_id,state,manifest_relpath,manifest_sha256,selection_json,summary_json,created_at) "
            "VALUES (?, ?, NULL, 'baseline', ?, ?, ?, ?, ?)",
            (dataset["id"], dataset["name"], dataset["manifest_relpath"], dataset["manifest_sha256"],
             encode(dataset["selection"]), encode(dataset["summary"]), dataset["created_at"]),
        )
        connection.executemany(
            "INSERT INTO training_dataset_members "
            "(dataset_id,sample_id,annotation_id,split,group_key) "
            "VALUES (:dataset_id,:sample_id,:annotation_id,:split,:group_key)", bundle["members"],
        )
        connection.execute(
            "INSERT INTO training_models "
            "(id,name,family,checkpoint_relpath,checkpoint_sha256,bundle_relpath,protected,state,metadata_json,created_at) "
            "VALUES (?,?,'siglip2_multisrc',?,?,?,1,'imported',?,?)",
            (model["id"], model["name"], model["checkpoint_relpath"], model["checkpoint_sha256"],
             model["bundle_relpath"], encode(model["metadata"]), model["created_at"]),
        )
        audit(connection, "baseline.import", dataset["id"], actor_id, {
            "manifest_sha256": dataset["manifest_sha256"], "summary": dataset["summary"],
            "checkpoint_sha256": model["checkpoint_sha256"], "at": timestamp(),
        })
    return {"dataset_id": dataset["id"], "idempotent": False}
