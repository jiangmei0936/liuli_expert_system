"""评分测试的共享夹具：合成评分结果（仅测试用）。"""

from __future__ import annotations

READY_RESULT = {
    "status_code": 200,
    "success": True,
    "art_type_recognized": True,
    "message": "评价完成",
    "data": {
        "score": {"total": 87, "grade": "良好"},
        "total_score": {"label": "85-89"},
        "metadata": {
            "art_type": "sketch",
            "art_type_cn": "素描",
            "detail_type": "真人头像",
        },
        "evaluation": {"overall_comment": "test"},
    },
}
