"""Only an administrator can turn an exact teacher revision into training truth."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from PIL import Image

from app import db
from app.config import DATA_DIR
from app.training.baseline.files import sha256, verified_copy
from app.training.catalog import RevisionConflict
from app.training.feedback_store import get_feedback
from app.training.storage import audit, encode, identifier, timestamp
from contracts.training import target_fields

_FORMATS = {
    "JPEG": ".jpg", "MPO": ".jpg", "PNG": ".png", "WEBP": ".webp",
    "TIFF": ".tiff", "BMP": ".bmp", "GIF": ".gif", "HEIF": ".heif", "AVIF": ".avif",
}


def input_path(feedback: dict) -> Path:
    candidates = [
        feedback.get(name) for name in ("input_relpath", "current_relpath", "training_relpath")
        if feedback.get(name)
    ]
    if not candidates:
        raise LookupError("反馈原图不可用")
    allowed = [DATA_DIR.resolve() / name for name in ("scores", "originals", "generated", "training/assets")]
    for relpath in candidates:
        path = (DATA_DIR / relpath).resolve()
        if not any(path.is_relative_to(root) for root in allowed):
            raise ValueError("反馈图片路径越界")
        if path.is_file():
            if path.stat().st_size > 80 * 1024 * 1024:
                raise ValueError("反馈图片超过安全大小")
            return path
    raise LookupError("反馈原图已缺失，不能加入训练数据")


def _asset(feedback: dict) -> dict:
    source = input_path(feedback)
    digest = sha256(source)
    if feedback.get("input_sha256") and digest != feedback["input_sha256"]:
        raise ValueError("原图与预测时的内容不同，不能核实为同一训练样本")
    with Image.open(source) as image:
        kind = image.format
        width, height = image.size
        if kind not in _FORMATS or width * height > 100_000_000:
            raise ValueError("反馈图片格式或尺寸不支持")
        image.verify()
    relpath = f"training/assets/{digest[:2]}/{digest}{_FORMATS[kind]}"
    verified_copy(source, DATA_DIR / relpath, digest)
    return {
        "sha256": digest, "relpath": relpath, "byte_size": source.stat().st_size,
        "width": width, "height": height,
        "media_type": "image/jpeg" if kind == "MPO" else Image.MIME.get(kind, "application/octet-stream"),
    }


def adjudicate(
    feedback_id: str, *, expected_seq: int, state: str, category: str | None = None,
    label: str | None = None, point_score: float | None = None, reason: str, actor_id: str,
) -> dict:
    feedback = get_feedback(feedback_id)
    if feedback is None:
        raise LookupError("反馈不存在")
    if state not in ("accepted", "corrected", "excluded", "disputed"):
        raise ValueError("未知核实结论")
    if not reason.strip() or len(reason) > 1000:
        raise ValueError("请填写不超过 1000 字的核实原因")
    if feedback["seq"] != expected_seq or not feedback["is_latest"]:
        raise RevisionConflict("教师反馈已有新修订，请刷新后重新核实")
    asset, target = None, None
    if state in ("accepted", "corrected"):
        proposal = feedback["proposal"]
        if state == "accepted":
            if label and label != proposal["label"] or point_score is not None and point_score != proposal["point_score"]:
                raise ValueError("修改教师标签请使用“修正后采纳”，不能伪装为原样采纳")
            label, point_score = proposal["label"], proposal["point_score"]
        if not label:
            raise ValueError("原评分无法明确映射到八档，请由管理员修正后采纳")
        target = target_fields(
            category=category or proposal["category"], label=label, point_score=point_score,
            weight=proposal["weight"] if state == "accepted" else 1.0,
        )
        if state == "accepted":
            target["label_type"] = proposal["label_type"]
        asset = _asset(feedback)
    with db.db_session() as connection:
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute(
            "SELECT MAX(seq) FROM training_feedback WHERE item_id=? AND user_id=?",
            (feedback["item_id"], feedback["user_id"]),
        ).fetchone()[0]
        if latest != expected_seq:
            raise RevisionConflict("教师反馈已有新修订，请刷新后重新核实")
        sample_id = annotation_id = None
        if asset and target:
            connection.execute(
                "INSERT OR IGNORE INTO training_assets (sha256,relpath,byte_size,width,height,media_type) "
                "VALUES (:sha256,:relpath,:byte_size,:width,:height,:media_type)", asset,
            )
            source_ref = f"feedback:{asset['sha256']}"
            previous = connection.execute(
                "SELECT s.id,a.revision,a.category_raw FROM training_samples s "
                "JOIN training_annotations a ON a.id=s.current_annotation_id WHERE s.source_ref=?",
                (source_ref,),
            ).fetchone()
            sample_id = previous["id"] if previous else uuid.uuid5(uuid.NAMESPACE_URL, source_ref).hex
            annotation_id = identifier("ann")
            if not previous:
                raw = {
                    "image": input_path(feedback).name, "feedback_id": feedback_id, "source": "platform_teacher",
                    "score_band_raw": label, "score": point_score, "teacher_snapshot": feedback["snapshot"],
                }
                connection.execute(
                    "INSERT INTO training_samples "
                    "(id,asset_sha256,source_ref,origin,source_group,raw_json,initial_split,current_annotation_id,created_at) "
                    "VALUES (?,?,?,'feedback','expert',?,'train',NULL,?)",
                    (sample_id, asset["sha256"], source_ref, encode(raw), timestamp()),
                )
            connection.execute(
                "INSERT INTO training_annotations "
                "(id,sample_id,revision,category,category_raw,label,label_id,point_score,soft_json,weight,label_type,"
                "quality_status,approval_status,reason,created_by,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,'approved',?,?,?)",
                (annotation_id, sample_id, previous["revision"] + 1 if previous else 1,
                 target["category"], previous["category_raw"] if previous else feedback.get("review_category") or "未分类",
                 label, target["label_id"], point_score, encode(target["soft"]), target["weight"],
                 target["label_type"], target["quality_status"], reason, actor_id, timestamp()),
            )
            connection.execute(
                "UPDATE training_samples SET current_annotation_id=? WHERE id=?", (annotation_id, sample_id),
            )
        elif feedback.get("adopted_annotation_id"):
            previous = connection.execute(
                "SELECT a.* FROM training_annotations a JOIN training_samples s ON s.current_annotation_id=a.id "
                "WHERE a.id=?", (feedback["adopted_annotation_id"],),
            ).fetchone()
            if previous:
                sample_id, annotation_id = previous["sample_id"], identifier("ann")
                connection.execute(
                    "INSERT INTO training_annotations "
                    "(id,sample_id,revision,category,category_raw,label,label_id,point_score,soft_json,weight,label_type,"
                    "quality_status,approval_status,reason,created_by,created_at) "
                    "SELECT ?,sample_id,revision+1,category,category_raw,label,label_id,point_score,soft_json,weight,label_type,"
                    "?,?,?, ?,? FROM training_annotations WHERE id=?",
                    (annotation_id, state, "excluded" if state == "excluded" else "pending", reason, actor_id, timestamp(), previous["id"]),
                )
                connection.execute("UPDATE training_samples SET current_annotation_id=? WHERE id=?", (annotation_id, sample_id))
        connection.execute(
            "INSERT INTO training_adjudications "
            "(id,feedback_id,state,category,label,point_score,reason,sample_id,annotation_id,actor_id,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (identifier("adjudication"), feedback_id, state, target["category"] if target else category,
             label, point_score, reason, sample_id, annotation_id, actor_id, timestamp()),
        )
        audit(connection, "feedback.adjudicate", feedback_id, actor_id, {
            "state": state, "sample_id": sample_id, "annotation_id": annotation_id, "reason": reason,
        })
    return get_feedback(feedback_id)
