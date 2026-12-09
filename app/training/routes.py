"""训练数据中心管理员 API：只转发 catalog 的领域结果，不做 SQL 和业务计算。"""

from __future__ import annotations

import math
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.training import catalog
from app.training.access import SingleAdmin
from app.training.catalog import RevisionConflict
from app.training.media import image_response
from app.training.schemas import AnnotationRevisionIn
from contracts.training import BANDS, CATEGORIES, SOURCE_IDS, SOURCE_NAMES, UNCLASSIFIED

router = APIRouter(prefix="/api/admin/training")

_CATEGORY_VALUES = (*CATEGORIES, UNCLASSIFIED)
_QUALITY_VALUES = ("valid", "unclassified", "invalid", "disputed", "excluded")
_SPLIT_VALUES = ("train", "val", "test")


def _reject(condition: bool, message: str) -> None:
    if condition:
        raise HTTPException(400, message)


@router.get("/overview")
def overview(admin: SingleAdmin):
    return {
        "ok": True,
        "summary": catalog.summary(),
        "models": catalog.list_models(),
        "datasets": catalog.list_datasets(),
        "metadata": {
            "categories": list(_CATEGORY_VALUES),
            "bands": list(BANDS),
            "sources": dict(SOURCE_NAMES),
            "quality_statuses": list(_QUALITY_VALUES),
            "splits": list(_SPLIT_VALUES),
        },
    }


@router.get("/samples")
def list_samples(
    admin: SingleAdmin,
    category: Optional[str] = None,
    label: Optional[str] = None,
    source_group: Optional[str] = None,
    split: Optional[str] = None,
    origin: Optional[str] = None,
    eligible: Optional[bool] = None,
    quality_status: Optional[str] = None,
    q: Optional[str] = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(40, ge=1, le=100),
):
    _reject(category is not None and category not in _CATEGORY_VALUES, "未知类别")
    _reject(label is not None and label not in BANDS, "未知八档")
    _reject(source_group is not None and source_group not in SOURCE_IDS, "未知来源")
    _reject(split is not None and split not in _SPLIT_VALUES, "未知数据划分")
    _reject(origin is not None and origin not in ("baseline", "feedback"), "未知样本来源类别")
    _reject(
        quality_status is not None and quality_status not in _QUALITY_VALUES,
        "未知质量状态",
    )
    if q is not None:
        q = q.strip()[:200] or None
    filters = {
        key: value
        for key, value in {
            "category": category,
            "label": label,
            "source_group": source_group,
            "split": split,
            "origin": origin,
            "eligible": eligible,
            "quality_status": quality_status,
            "q": q,
        }.items()
        if value is not None
    }
    try:
        result = catalog.list_samples(filters, offset=offset, limit=limit)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "total": result["total"], "items": result["items"]}


@router.get("/samples/{sample_id}")
def sample_detail(sample_id: str, admin: SingleAdmin):
    dto = catalog.get_sample(sample_id)
    if dto is None:
        raise HTTPException(404, "样本不存在")
    return {"ok": True, "sample": dto}


@router.put("/samples/{sample_id}/annotation")
def revise_annotation(sample_id: str, body: AnnotationRevisionIn, admin: SingleAdmin):
    _reject(body.category not in _CATEGORY_VALUES, "未知类别")
    _reject(body.label not in BANDS, "未知八档")
    _reject(
        body.point_score is not None
        and (not math.isfinite(body.point_score) or not 0 <= body.point_score <= 100),
        "点分必须是 0-100 的有限数值",
    )
    _reject(not body.reason.strip(), "修订原因不能为空")
    try:
        dto = catalog.revise_sample(
            sample_id,
            expected_annotation_id=body.expected_annotation_id,
            category=body.category,
            label=body.label,
            point_score=body.point_score,
            quality_status=body.quality_status,
            reason=body.reason.strip(),
            actor_id=str(admin["id"]),
        )
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "sample": dto}


@router.get("/samples/{sample_id}/image")
def sample_image(sample_id: str, admin: SingleAdmin, thumbnail: bool = False) -> FileResponse:
    asset = catalog.get_asset(sample_id)
    if asset is None:
        raise HTTPException(404, "样本资产不存在")
    return image_response(asset, thumbnail)


@router.get("/datasets")
def list_datasets(admin: SingleAdmin):
    return {"ok": True, "items": catalog.list_datasets()}


@router.get("/datasets/{dataset_id}")
def dataset_detail(dataset_id: str, admin: SingleAdmin):
    dto = catalog.get_dataset(dataset_id)
    if dto is None:
        raise HTTPException(404, "数据集版本不存在")
    return {"ok": True, "dataset": dto}


@router.get("/models")
def list_models(admin: SingleAdmin):
    return {"ok": True, "items": catalog.list_models()}
