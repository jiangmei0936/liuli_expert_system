"""历史兼容解析：老版本评分正文里的定界块与档位兜底解析。

历史数据修复脚本已随 scripts/ 移除；这些导出仅为旧调用方做兼容 re-export。
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

# 课程推荐卡定界块：老版本正文里会带，历史修复脚本移除后仅作兼容导出
REC_MARKER = "<<<REC_RESULT_RAW_JSON>>>"

# 无评分数据时从正文兜底解析分数（历史数据修复用）：
# 1) 加粗档位行，如「**85-89分（优秀档）**」（线上偶发漏掉闭合 **，结尾不强制）
BAND_LINE_RE = re.compile(
    r"\*\*(\d{2,3})\s*[-–—~]\s*(\d{2,3})\s*分[（(]([^（）()]{1,12}?)档?[）)]"
)
# 2) Stage4 草稿降级时正文里带的 JSON 字段，如 "score_band": "80-84"
BAND_JSON_RE = re.compile(r'"(?:score_band|label)"\s*:\s*"(\d{2,3})-(\d{2,3})"')


def _grade_from_phrase(phrase: str) -> str:
    """把正文里的档位描述（优秀档/良好档上沿/中等偏上档…）归一到标准 grade 枚举。"""
    text = (phrase or "").strip()
    if "优秀" in text:
        return "优秀"
    if "良好" in text:
        return "良好"
    if "中等" in text or "及格" in text or "中档" in text:
        return "中等"
    if "待提升" in text or "较差" in text:
        return "待提升"
    return ""


def _clean_band(low: int, high: int) -> Optional[str]:
    """校验区间像标准联考档（5 分步进，95-98 特例），返回 label 或 None。"""
    if 0 <= low <= high <= 100 and low % 5 == 0 and high - low in (3, 4):
        return f"{low}-{high}"
    return None


def parse_band_from_text(text: str) -> Optional[Tuple[str, str]]:
    """从正文解析（label, grade），供存量数据修复脚本使用；解析不到返回 None。"""
    for pattern in (BAND_LINE_RE, BAND_JSON_RE):
        match = pattern.search(text or "")
        if not match:
            continue
        low, high = int(match.group(1)), int(match.group(2))
        label = _clean_band(low, high)
        if not label:
            continue
        grade = _grade_from_phrase(match.group(3)) if pattern is BAND_LINE_RE else ""
        return label, grade
    return None
