"""路径、环境与常量。不读取或打印密钥内容。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ORIGINALS_DIR = DATA_DIR / "originals"
GENERATED_DIR = DATA_DIR / "generated"
WORK_DIR = DATA_DIR / "work"
SCORES_DIR = DATA_DIR / "scores"
STATIC_DIR = ROOT / "static"
DB_PATH = DATA_DIR / "app.db"

# 环境变量优先级：进程环境 > 项目 .env。已存在的进程环境变量一律不被改写。
load_dotenv(ROOT / ".env", override=False)

SESSION_DAYS = 30
# 专家和管理员各用一套 Cookie，同一浏览器可以同时开前台和后台，互不顶号
COOKIE_NAME = "eval_session"
ADMIN_COOKIE_NAME = "eval_admin_session"
USER_SCOPE = "user"
ADMIN_SCOPE = "admin"

SCORE_BANDS = ["50", "55", "60", "65", "70", "75", "80", "85", "90", "95-98"]
DEFAULT_CATEGORY = "sketch"
DEFAULT_SUBCATEGORY = "portrait"
ALLOWED_KINDS = ("generate", "repaint")
ALLOWED_CATEGORIES = ("sketch", "color", "speed_sketch")

# 评分审判的七个画种类别。AI 评分给的是「素描 + 真人头像」这类组合（老数据直接给
# 「素描头像」这种成品标签），统一折算到这七类上，每类每天单独算配额。
REVIEW_CATEGORIES = (
    "素描头像",
    "素描静物",
    "色彩静物",
    "色彩风景",
    "单人速写",
    "多人速写",
    "场景速写",
)
# 每个专家每天每个类别最多推多少张：评完就等第二天，不让人一口气刷完整库
REVIEW_DAILY_QUOTA_DEFAULT = 15

# 来源分评分者的优先级（兜底推送用，高者优先）：AI 档推不满时，先按徐澜、再按作业/考试
SOURCE_SCORER_PRIORITY = ("徐澜", "作业", "考试")

# 联考总分档。高分段与线上 FINE_SCORE_BAND_TABLE 对齐；
# 50 分以下是弱卷区间，专家只判一档就够，不再往下细分。
LOW_BAND_LABEL = "50以下"
REVIEW_SCORE_BANDS = [
    "95-98",
    "90-94",
    "85-89",
    "80-84",
    "75-79",
    "70-74",
    "65-69",
    "60-64",
    "55-59",
    "50-54",
    LOW_BAND_LABEL,
]
REVIEW_BAND_RANGE = {
    "95-98": (95, 98),
    "90-94": (90, 94),
    "85-89": (85, 89),
    "80-84": (80, 84),
    "75-79": (75, 79),
    "70-74": (70, 74),
    "65-69": (65, 69),
    "60-64": (60, 64),
    "55-59": (55, 59),
    "50-54": (50, 54),
    LOW_BAND_LABEL: (0, 49),
}
# 合并成「50以下」之前落库的细分标签，以及模型自己会给出的同类标签（如 30-34），
# 统计时一律折算到最后一档，历史审判记录不至于因为改档表而丢出统计外。
LEGACY_REVIEW_BANDS = {
    "45-49": LOW_BAND_LABEL,
    "40-44": LOW_BAND_LABEL,
    "35-39": LOW_BAND_LABEL,
    "30-34": LOW_BAND_LABEL,
}
# 历史标签的真实区间，只用于估算修正分中点（新档表里只有「50以下」这一档）
LEGACY_BAND_RANGE = {
    "45-49": (45, 49),
    "40-44": (40, 44),
    "35-39": (35, 39),
    "30-34": (30, 34),
}
VERDICTS = ("agree", "disagree")
SCORE_ITEM_STATUSES = ("pending", "scoring", "ready", "gated", "failed")

PASSWORD_MIN_LEN = 6
USERNAME_MIN_LEN = 2
USERNAME_MAX_LEN = 32


def admin_usernames() -> set:
    """管理员用户名白名单，运行时读取以便 .env 生效。名单外的账号一律是普通专家。"""
    raw = os.getenv("ADMIN_USERNAMES", "admin")
    return {name.strip() for name in raw.split(",") if name.strip()}


def admin_bootstrap_password() -> str:
    """白名单里的管理员账号不存在时，用这个密码自动建号。"""
    return (os.getenv("ADMIN_PASSWORD") or "admin123456").strip()


def admin_password_reset() -> bool:
    """忘记管理员密码时的唯一恢复途径：置 1 重启一次，把密码强制改回 ADMIN_PASSWORD。"""
    return (os.getenv("ADMIN_PASSWORD_RESET") or "").strip().lower() in {"1", "true", "yes"}


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name) or default)
    except ValueError:
        return default


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.getenv(name) or default)
    except ValueError:
        return default


def scoring_service_timeout() -> float:
    """评分服务 HTTP 读超时；调用超时不会终止服务内正在执行的评分。"""
    return _float_env("SCORING_SERVICE_TIMEOUT", 900.0)


def scoring_workers() -> int:
    return max(1, min(8, _int_env("SCORING_WORKERS", 2)))


def review_daily_quota() -> int:
    """每个专家每个画种类别每天推出去的张数，可用 REVIEW_DAILY_QUOTA 覆盖。"""
    return max(1, min(500, _int_env("REVIEW_DAILY_QUOTA", REVIEW_DAILY_QUOTA_DEFAULT)))


def ensure_dirs() -> None:
    for path in (
        DATA_DIR,
        ORIGINALS_DIR,
        GENERATED_DIR,
        WORK_DIR,
        SCORES_DIR,
        STATIC_DIR,
    ):
        path.mkdir(parents=True, exist_ok=True)


def bootstrap_env() -> None:
    """平台引导：确保目录并加载项目 .env（进程环境优先，重复调用幂等）。"""
    ensure_dirs()
    load_dotenv(ROOT / ".env", override=False)
