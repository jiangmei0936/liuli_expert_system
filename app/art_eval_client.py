"""兼容门面：评画调用实现已迁到 ``app.scoring`` 包。

保留本模块仅为兼容旧脚本与已在跑的进程引用；新代码请直接使用
``app.scoring.service`` / ``app.scoring.results`` 等 canonical 模块。
"""

from app.scoring.legacy import REC_MARKER, parse_band_from_text
from app.scoring.models import ArtEvalError, ScoreResult
from app.scoring.results import build_result
from app.scoring.service import health, score_image

__all__ = [
    "ArtEvalError",
    "ScoreResult",
    "build_result",
    "REC_MARKER",
    "parse_band_from_text",
    "score_image",
    "health",
]
