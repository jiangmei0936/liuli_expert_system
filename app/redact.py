"""兼容门面：脱敏工具已迁到 ``app.common.redact``。"""

from app.common.redact import scrub

__all__ = ["scrub"]
