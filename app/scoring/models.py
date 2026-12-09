"""评分结果的公共数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


class ArtEvalError(RuntimeError):
    """评分系统返回了不可用的结果。"""


@dataclass
class ScoreResult:
    """一次评分调用的结果，字段直接对应 score_items 表。"""

    status: str  # ready | gated
    image_url: str
    comment: str
    score_total: Optional[float] = None
    score_label: str = ""
    grade: str = ""
    art_type: str = ""
    art_type_cn: str = ""
    detail_type: str = ""
    card: Dict[str, Any] = field(default_factory=dict)
