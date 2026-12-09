"""画种类别校验与人工指派：本地模型不识别画种，分类由上传/管理端选定。"""

from __future__ import annotations

from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.auth import require_admin
from app.config import REVIEW_CATEGORIES
from app.db import get_score_item, set_score_item_category


def validate_category(value: Any) -> Optional[str]:
    """归一化并校验画种类别；不属于七个类别时返回 None。"""
    label = str(value or "").strip()
    return label if label in REVIEW_CATEGORIES else None


class CategoryUpdate(BaseModel):
    review_category: str


router = APIRouter(prefix="/api/admin/score-items", tags=["scoring"])


@router.put("/{item_id}/category")
def set_item_category(
    item_id: str, body: CategoryUpdate, _admin: Dict = Depends(require_admin)
) -> Dict[str, Any]:
    """人工指派画种：旧未分类/失败条目选定后即可重新评分。"""
    category = validate_category(body.review_category)
    if category is None:
        raise HTTPException(400, f"无效画种，必须是：{' / '.join(REVIEW_CATEGORIES)}")
    # 单条 UPDATE 原子完成存在性+非 scoring 守卫，check-then-write 无竞态
    if set_score_item_category(item_id, category):
        return {"ok": True, "id": item_id, "review_category": category}
    item = get_score_item(item_id)
    if item is None:
        raise HTTPException(404, "评分条目不存在")
    raise HTTPException(409, "条目正在评分中，稍后重试")
