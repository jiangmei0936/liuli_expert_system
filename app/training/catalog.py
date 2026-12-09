"""Versioned sample reads and corrections. All dataset counts use explicit rows."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app import db
from app.training.storage import audit, encode, identifier, init_schema, timestamp
from contracts.training import summarize, target_fields

_SELECT = """
SELECT s.id,s.asset_sha256,s.source_group,s.origin,s.initial_split,s.raw_json,
       a.id AS annotation_id,a.revision,a.category,a.category_raw,a.label,a.label_id,
       a.point_score,a.soft_json,a.weight,a.label_type,a.quality_status,a.approval_status,
       a.reason,a.created_at
FROM training_samples s
JOIN training_annotations a ON a.id=s.current_annotation_id
"""


class RevisionConflict(ValueError):
    pass


def _sample(row) -> dict:
    item = dict(row)
    raw = json.loads(item.pop("raw_json"))
    item["soft"] = json.loads(item.pop("soft_json"))
    item["original_name"] = Path(raw.get("image", "")).name
    item["eligible"] = item["quality_status"] == "valid" and item["approval_status"] in ("baseline", "approved")
    return item


def _filter(filters: dict) -> tuple[str, list]:
    clauses, values = [], []
    columns = {
        "category": "a.category", "label": "a.label", "source_group": "s.source_group",
        "split": "s.initial_split", "quality_status": "a.quality_status",
        "origin": "s.origin",
    }
    for key, column in columns.items():
        if filters.get(key):
            clauses.append(f"{column}=?")
            values.append(filters[key])
    if filters.get("q"):
        clauses.append("(s.id=? OR s.raw_json LIKE ? ESCAPE '\\')")
        text = str(filters["q"])
        escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        values.extend((text, f"%{escaped}%"))
    if filters.get("eligible") is not None:
        valid = "(a.quality_status='valid' AND a.approval_status IN ('baseline','approved'))"
        clauses.append(valid if filters["eligible"] else f"NOT {valid}")
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


def list_samples(filters: dict, offset: int = 0, limit: int = 40) -> dict:
    init_schema()
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError("分页范围无效")
    where, values = _filter(filters)
    with db.db_session() as connection:
        total = connection.execute(
            "SELECT COUNT(*) FROM training_samples s "
            "JOIN training_annotations a ON a.id=s.current_annotation_id" + where, values,
        ).fetchone()[0]
        rows = connection.execute(
            _SELECT + where + " ORDER BY s.created_at,s.id LIMIT ? OFFSET ?", [*values, limit, offset],
        ).fetchall()
    return {"total": total, "items": [_sample(row) for row in rows]}


def summary() -> dict:
    init_schema()
    with db.db_session() as connection:
        rows = connection.execute(
            "SELECT s.asset_sha256,s.source_group,s.origin,s.initial_split AS split,"
            "a.category,a.category_raw,a.label,a.quality_status,a.approval_status FROM training_samples s "
            "JOIN training_annotations a ON a.id=s.current_annotation_id"
        ).fetchall()
    return summarize(dict(row) for row in rows)


def get_sample(sample_id: str) -> dict | None:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute(_SELECT + " WHERE s.id=?", (sample_id,)).fetchone()
        if row is None:
            return None
        result = _sample(row)
        result["raw"] = json.loads(row["raw_json"])
        result["history"] = [
            {**dict(record), "soft": json.loads(record["soft_json"])}
            for record in connection.execute(
                "SELECT * FROM training_annotations WHERE sample_id=? ORDER BY revision DESC",
                (sample_id,),
            ).fetchall()
        ]
        result["versions"] = [
            dict(record) for record in connection.execute(
                "SELECT d.id,d.name,m.split,m.annotation_id FROM training_dataset_members m "
                "JOIN training_datasets d ON d.id=m.dataset_id WHERE m.sample_id=? "
                "ORDER BY d.created_at DESC", (sample_id,),
            ).fetchall()
        ]
    return result


def get_asset(sample_id: str) -> dict | None:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute(
            "SELECT f.* FROM training_samples s JOIN training_assets f ON f.sha256=s.asset_sha256 "
            "WHERE s.id=?", (sample_id,),
        ).fetchone()
    return dict(row) if row else None


def list_models() -> list[dict]:
    init_schema()
    with db.db_session() as connection:
        rows = connection.execute(
            "SELECT id,name,family,checkpoint_sha256,protected,state,metadata_json,created_at,deleted_at "
            "FROM training_models ORDER BY created_at DESC"
        ).fetchall()
    return [
        {**{key: row[key] for key in row.keys() if key != "metadata_json"},
         "metadata": json.loads(row["metadata_json"]), "protected": bool(row["protected"])}
        for row in rows
    ]


def _dataset(row) -> dict:
    return {
        **{key: row[key] for key in row.keys() if key not in ("summary_json", "selection_json")},
        "summary": json.loads(row["summary_json"]), "selection": json.loads(row["selection_json"]),
    }


def list_datasets() -> list[dict]:
    init_schema()
    with db.db_session() as connection:
        rows = connection.execute("SELECT * FROM training_datasets ORDER BY created_at DESC").fetchall()
    return [_dataset(row) for row in rows]


def get_dataset(dataset_id: str) -> dict | None:
    init_schema()
    with db.db_session() as connection:
        row = connection.execute("SELECT * FROM training_datasets WHERE id=?", (dataset_id,)).fetchone()
        if row is None:
            return None
        result = _dataset(row)
        result["members"] = [
            dict(member) for member in connection.execute(
                "SELECT m.sample_id,m.annotation_id,m.split,m.group_key,a.category,a.label "
                "FROM training_dataset_members m JOIN training_annotations a ON a.id=m.annotation_id "
                "WHERE m.dataset_id=? ORDER BY m.sample_id LIMIT 100", (dataset_id,),
            ).fetchall()
        ]
    return result


def revise_sample(
    sample_id: str, *, expected_annotation_id: str, category: str, label: str,
    point_score: float | None = None, quality_status: str = "valid",
    reason: str, actor_id: str,
) -> dict:
    init_schema()
    if not reason.strip() or len(reason) > 1000:
        raise ValueError("请填写不超过 1000 字的修订原因")
    if quality_status not in ("valid", "unclassified", "invalid", "disputed", "excluded"):
        raise ValueError("未知的数据质量状态")
    fields = target_fields(category=category, label=label, point_score=point_score)
    if quality_status != "valid":
        fields["quality_status"] = quality_status
    try:
        with db.db_session() as connection:
            previous = connection.execute(_SELECT + " WHERE s.id=?", (sample_id,)).fetchone()
            if previous is None:
                raise LookupError("样本不存在")
            if previous["annotation_id"] != expected_annotation_id:
                raise RevisionConflict("标注已被修改，请刷新后重试")
            # Correcting only the category must not harden the original soft targets.
            if point_score is None and label == previous["label"] and previous["label_type"] == "SOFT":
                fields["soft"] = json.loads(previous["soft_json"])
                fields["label_type"] = "SOFT"
            fields["weight"] = previous["weight"]
            annotation_id = identifier("ann")
            connection.execute(
                "INSERT INTO training_annotations "
                "(id,sample_id,revision,category,category_raw,label,label_id,point_score,soft_json,"
                "weight,label_type,quality_status,approval_status,reason,created_by,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (annotation_id, sample_id, previous["revision"] + 1, category, previous["category_raw"],
                 label, fields["label_id"], point_score, encode(fields["soft"]), fields["weight"],
                 fields["label_type"], fields["quality_status"], "approved", reason, actor_id, timestamp()),
            )
            changed = connection.execute(
                "UPDATE training_samples SET current_annotation_id=? WHERE id=? AND current_annotation_id=?",
                (annotation_id, sample_id, expected_annotation_id),
            ).rowcount
            if changed != 1:
                raise RevisionConflict("标注已被修改，请刷新后重试")
            audit(connection, "annotation.revise", sample_id, actor_id, {
                "previous": expected_annotation_id, "current": annotation_id, "reason": reason,
            })
    except sqlite3.IntegrityError as exc:
        raise RevisionConflict("标注版本发生冲突，请刷新后重试") from exc
    return get_sample(sample_id)  # type: ignore[return-value]
