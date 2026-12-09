"""Explicit selection and immutable dataset publication, independent of training."""

from __future__ import annotations

import json

from app import db
from app.config import DATA_DIR
from app.training.baseline.files import immutable_text
from app.training.catalog import RevisionConflict, _filter, get_dataset
from app.training.storage import audit, encode, identifier, init_schema, timestamp
from contracts.datasets import SPLIT_ALGORITHM, assign_splits
from contracts.training import SOURCE_IDS, summarize

_ROWS = """
SELECT s.id,s.asset_sha256,s.origin,s.source_group,s.raw_json,s.initial_split,
       a.id AS annotation_id,a.revision,a.category,a.category_raw,a.label,a.label_id,
       a.point_score,a.soft_json,a.weight,a.label_type,a.quality_status,a.approval_status,
       f.relpath,COALESCE(g.group_key,s.asset_sha256) AS group_key,
       (SELECT m.split FROM training_dataset_members m
        WHERE m.dataset_id='B0' AND m.group_key=s.asset_sha256 LIMIT 1) AS b0_split
FROM training_samples s JOIN training_annotations a ON a.id=s.current_annotation_id
JOIN training_assets f ON f.sha256=s.asset_sha256
LEFT JOIN training_work_groups g ON g.sample_id=s.id
"""


def _selected(filters: dict | None, sample_ids: list[str] | None) -> list[dict]:
    init_schema()
    if filters is not None and sample_ids is not None:
        raise ValueError("筛选条件与明确样本 ID 只能选择一种")
    if sample_ids is not None and (not sample_ids or len(sample_ids) > 100_000):
        raise ValueError("请选择 1-100000 个样本")
    with db.db_session() as connection:
        connection.execute("BEGIN")
        if sample_ids is None:
            where, parameters = _filter(filters or {})
            rows = connection.execute(_ROWS + where + " ORDER BY s.id LIMIT 100001", parameters).fetchall()
        else:
            requested = list(dict.fromkeys(sample_ids))
            rows = []
            for start in range(0, len(requested), 800):
                chunk = requested[start:start + 800]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(connection.execute(_ROWS + f" WHERE s.id IN ({placeholders})", chunk).fetchall())
            if len(rows) != len(requested):
                raise ValueError("部分已选样本不存在")
    if len(rows) > 100_000:
        raise ValueError("单个数据版本最多包含 100000 个样本")
    return [dict(row) for row in sorted(rows, key=lambda r: r["id"])]


def preview(filters: dict | None = None, sample_ids: list[str] | None = None) -> dict:
    rows = _selected(filters, sample_ids)
    by_asset = {}
    for row in rows:
        by_asset.setdefault(row["asset_sha256"], []).append({
            key: row[key] for key in ("id", "origin", "label", "annotation_id", "category")
        })
    return {
        "sample_ids": [row["id"] for row in rows],
        "annotation_ids": {row["id"]: row["annotation_id"] for row in rows},
        "summary": summarize({**row, "split": row["initial_split"]} for row in rows),
        "duplicates": [
            {"asset_sha256": digest, "samples": samples}
            for digest, samples in by_asset.items() if len(samples) > 1
        ],
    }


def publish(
    name: str, sample_ids: list[str], *, mode: str = "preserve", ratios: tuple = (0.8, 0.1, 0.1),
    seed: int = 42, protect_b0_test: bool = True, overrides: dict | None = None,
    actor_id: str, parent_id: str | None = "B0",
) -> dict:
    if not name.strip() or len(name) > 100:
        raise ValueError("数据版本名称需为 1-100 字")
    rows = _selected(None, sample_ids)
    if any(row["quality_status"] != "valid" or row["approval_status"] not in ("baseline", "approved") for row in rows):
        raise ValueError("已选样本含未分类、未核实、争议或排除记录；不会静默丢弃，请调整选择")
    assigned = assign_splits(
        rows, mode=mode, ratios=ratios, seed=seed, protect_b0_test=protect_b0_test, overrides=overrides,
    )
    dataset_id = identifier("dataset")
    canonical = []
    for row in rows:
        raw = json.loads(row["raw_json"])
        canonical.append({
            "sample_id": row["id"], "annotation_id": row["annotation_id"],
            "image": row["relpath"], "asset_sha256": row["asset_sha256"],
            "group_key": row["group_key"], "category": row["category"], "category_raw": row["category_raw"],
            "label": row["label"], "label_id": row["label_id"],
            "point_score": row["point_score"], "label_type": row["label_type"],
            "soft": json.loads(row["soft_json"]), "weight": row["weight"],
            "source_group": row["source_group"], "src_id": SOURCE_IDS[row["source_group"]],
            "source": raw.get("source", row["origin"]), "split": assigned[row["id"]],
            "score_band_raw": raw.get("score_band_raw", row["label"])
            if row["origin"] == "baseline" and row["revision"] == 1 else row["label"],
            "lineage": {"origin": row["origin"], "revision": row["revision"], "raw_md5": raw.get("md5")},
        })
    summary = summarize({**row, "split": assigned[row["id"]]} for row in rows)
    selection = {
        "mode": mode, "algorithm": SPLIT_ALGORITHM, "target_ratios": list(ratios),
        "seed": seed, "protect_b0_test": protect_b0_test, "overrides": overrides or {},
        "actual_counts": summary["split"], "note": "按作品组分配，目标比例不保证等于实际比例",
    }
    relpath = f"training/versions/{dataset_id}/manifest.jsonl"
    manifest_hash = immutable_text(DATA_DIR / relpath, "".join(encode(row) + "\n" for row in canonical))
    with db.db_session() as connection:
        connection.execute("BEGIN IMMEDIATE")
        for start in range(0, len(rows), 800):
            expected = {row["id"]: row for row in rows[start:start + 800]}
            placeholders = ",".join("?" for _ in expected)
            actual = connection.execute(
                "SELECT s.id,s.current_annotation_id,COALESCE(g.group_key,s.asset_sha256) AS group_key "
                "FROM training_samples s LEFT JOIN training_work_groups g ON g.sample_id=s.id "
                f"WHERE s.id IN ({placeholders})", list(expected),
            ).fetchall()
            if len(actual) != len(expected) or any(
                row["current_annotation_id"] != expected[row["id"]]["annotation_id"]
                or row["group_key"] != expected[row["id"]]["group_key"] for row in actual
            ):
                raise RevisionConflict("选样期间标注或作品分组已改变，请刷新预览后重新发布")
        selection["feedback_sequence"] = connection.execute(
            "SELECT COALESCE(MAX(seq),0) FROM training_feedback"
        ).fetchone()[0]
        if parent_id and not connection.execute("SELECT 1 FROM training_datasets WHERE id=?", (parent_id,)).fetchone():
            raise ValueError("父数据版本不存在")
        connection.execute(
            "INSERT INTO training_datasets "
            "(id,name,parent_id,state,manifest_relpath,manifest_sha256,selection_json,summary_json,created_at) "
            "VALUES (?,?,?,'published',?,?,?,?,?)",
            (dataset_id, name.strip(), parent_id, relpath, manifest_hash, encode(selection), encode(summary), timestamp()),
        )
        connection.executemany(
            "INSERT INTO training_dataset_members (dataset_id,sample_id,annotation_id,split,group_key) VALUES (?,?,?,?,?)",
            [(dataset_id, row["id"], row["annotation_id"], assigned[row["id"]], row["group_key"]) for row in rows],
        )
        audit(connection, "dataset.publish", dataset_id, actor_id, {
            "manifest_sha256": manifest_hash, "selection": selection, "summary": summary,
        })
    return get_dataset(dataset_id)


def changes(reference_id: str | None = None) -> dict:
    """Compare content/annotation membership, never consume samples on a failed run."""
    init_schema()
    with db.db_session() as connection:
        connection.execute("BEGIN")
        online = connection.execute(
            "SELECT m.metadata_json FROM training_deployments d JOIN training_models m ON m.id=d.model_key "
            "WHERE d.state='active'"
        ).fetchone()
        online_reference = json.loads(online["metadata_json"]).get("dataset_id") if online else None
        reference_id = reference_id or online_reference or "B0"
        reference = connection.execute(
            "SELECT id,name,created_at,selection_json FROM training_datasets WHERE id=?", (reference_id,),
        ).fetchone()
        if reference is None:
            raise LookupError("参照数据版本不存在")
        members = connection.execute(
            "SELECT m.annotation_id,s.asset_sha256 FROM training_dataset_members m "
            "JOIN training_samples s ON s.id=m.sample_id WHERE m.dataset_id=?", (reference_id,),
        ).fetchall()
        current = connection.execute(
            "SELECT s.id,s.asset_sha256,s.current_annotation_id,a.quality_status,a.approval_status "
            "FROM training_samples s JOIN training_annotations a ON a.id=s.current_annotation_id"
        ).fetchall()
        uploads = connection.execute(
            "SELECT p.input_sha256 FROM score_items s JOIN training_predictions p ON p.id=s.prediction_id "
            "WHERE p.input_sha256<>''"
        ).fetchall()
        pending = connection.execute(
            "SELECT a.state FROM training_feedback f LEFT JOIN training_adjudications a ON a.seq=("
            "SELECT MAX(a2.seq) FROM training_adjudications a2 WHERE a2.feedback_id=f.id) "
            "WHERE NOT EXISTS (SELECT 1 FROM training_feedback newer "
            "WHERE newer.item_id=f.item_id AND newer.user_id=f.user_id AND newer.seq>f.seq)"
        ).fetchall()
        watermark = json.loads(reference["selection_json"]).get("feedback_sequence", 0)
        newer_feedback = connection.execute(
            "SELECT COUNT(*) FROM training_feedback WHERE seq>?", (watermark,),
        ).fetchone()[0]
    known_images = {row["asset_sha256"] for row in members}
    known_annotations = {row["annotation_id"] for row in members}
    all_images = {row["asset_sha256"] for row in current} | {row["input_sha256"] for row in uploads}
    eligible = [
        row for row in current if row["quality_status"] == "valid"
        and row["approval_status"] in ("baseline", "approved")
    ]
    unseen = [row for row in eligible if row["current_annotation_id"] not in known_annotations]
    return {
        "reference": {"id": reference["id"], "name": reference["name"], "created_at": reference["created_at"]},
        "online_reference_id": online_reference,
        "notice": "按冻结版本成员比较；未部署的实验不会消耗新增数据。"
        if online_reference else "在线外部模型未登记训练数据版本；默认参照 B0，不推断其训练血缘。",
        "counts": {
            "new_images": len(all_images - known_images),
            "unseen_eligible_annotations": len(unseen),
            "changed_existing_images": len({row["asset_sha256"] for row in unseen} & known_images),
            "pending_feedback": sum(row["state"] is None for row in pending),
            "disputed_feedback": sum(row["state"] == "disputed" for row in pending),
            "new_feedback_revisions": newer_feedback,
        },
        "new_eligible_sample_ids": [row["id"] for row in unseen],
    }
