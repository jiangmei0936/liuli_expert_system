"""数据版本预览与发布管理员 API：选择/划分/冻结逻辑全部委托领域核心模块。"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException

from app.training.access import SingleAdmin
from app.training.catalog import RevisionConflict
from app.training.p2_schemas import PublishBody, SelectionPreviewBody
from contracts.training import BANDS, CATEGORIES, SOURCE_IDS, UNCLASSIFIED

router = APIRouter(prefix="/api/admin/training")

_CATEGORY_VALUES = (*CATEGORIES, UNCLASSIFIED)
_QUALITY_VALUES = ("valid", "unclassified", "invalid", "disputed", "excluded")
_SPLIT_VALUES = ("train", "val", "test")
_ORIGIN_VALUES = ("baseline", "feedback")
_FILTER_KEYS = {
    "category", "label", "source_group", "split", "origin",
    "eligible", "quality_status", "q",
}
_VALUE_DOMAIN = {
    "category": _CATEGORY_VALUES,
    "label": BANDS,
    "source_group": SOURCE_IDS,
    "split": _SPLIT_VALUES,
    "origin": _ORIGIN_VALUES,
    "quality_status": _QUALITY_VALUES,
}


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, RevisionConflict):
        return HTTPException(409, str(exc))
    if isinstance(exc, LookupError):
        return HTTPException(404, str(exc))
    return HTTPException(400, str(exc))


def _filters(raw: dict) -> dict:
    unknown = set(raw) - _FILTER_KEYS
    if unknown:
        raise HTTPException(400, f"未知筛选字段: {','.join(sorted(unknown))}")
    filters = {}
    for key, value in raw.items():
        if value is None or value == "":
            continue
        if key == "eligible":
            # 浏览器传 'true'/'false' 字符串；任意其他值（含数字）一律拒绝
            if isinstance(value, bool):
                filters[key] = value
            elif value in ("true", "false"):
                filters[key] = value == "true"
            else:
                raise HTTPException(400, "eligible 只接受 true/false")
            continue
        if not isinstance(value, str):
            raise HTTPException(400, f"筛选字段 {key} 只接受字符串值")
        if key == "q":
            value = value.strip()
            if not value:
                continue
            if len(value) > 200:
                raise HTTPException(400, "搜索关键词最多 200 字")
        elif value not in _VALUE_DOMAIN[key]:
            raise HTTPException(400, f"筛选字段 {key} 取值未知")
        filters[key] = value
    return filters


@router.post("/selection/preview")
def selection_preview(body: SelectionPreviewBody, admin: SingleAdmin):
    from app.training import datasets

    if body.filters is not None and body.sample_ids is not None:
        raise HTTPException(400, "筛选与手动勾选只能选其一")
    filters = _filters(body.filters) if body.filters is not None else None
    try:
        result = datasets.preview(filters=filters, sample_ids=body.sample_ids)
    except (ValueError, LookupError) as exc:
        raise _fail(exc) from exc
    return {"ok": True, **result}


@router.get("/selection/changes")
def selection_changes(admin: SingleAdmin, reference_id: Optional[str] = None):
    from app.training import datasets

    try:
        result = datasets.changes(reference_id or None)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, **result}


@router.post("/datasets")
def publish_dataset(body: PublishBody, admin: SingleAdmin):
    from app.training import datasets

    if body.mode not in ("preserve", "stratified_hash"):
        raise HTTPException(400, "不支持的数据划分方式")
    overrides = None
    if body.overrides:
        bad = set(body.overrides.values()) - set(_SPLIT_VALUES)
        if bad:
            raise HTTPException(400, "手工划分只支持 train/val/test")
        overrides = dict(body.overrides)
    try:
        dto = datasets.publish(
            body.name.strip(),
            list(body.sample_ids),
            mode=body.mode,
            ratios=(body.ratios.train, body.ratios.val, body.ratios.test),
            seed=body.seed,
            protect_b0_test=body.protect_b0_test,
            overrides=overrides,
            actor_id=str(admin["id"]),
            parent_id=body.parent_id,
        )
    except (RevisionConflict, ValueError, LookupError) as exc:
        raise _fail(exc) from exc
    return {"ok": True, "dataset": dto}
