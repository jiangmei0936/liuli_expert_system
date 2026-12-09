"""错误/日志诊断脱敏：把环境里的密钥值与常见凭证形态从文本中抹掉。

用于评分子进程错误信封、父进程日志尾部、预检异常摘要等会进入 DB / 后台
展示的诊断文本。先做 ``scrub`` 再截断，避免截断把密钥切成半截漏出去。
"""

from __future__ import annotations

import os
import re
from typing import List

_PLACEHOLDER = "***"

# 以这些后缀结尾的环境变量，其值在诊断文本里一律替换成 ***
_SECRET_ENV_SUFFIXES = (
    "_API_KEY",
    "_ACCESS_KEY_ID",
    "_ACCESS_KEY_SECRET",
    "_PASSWORD",
    "_TOKEN",
    "_SECRET",
)

# 常见凭证形态：
# - Authorization: Bearer xxx
_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{4,}")
# - URL 内嵌用户口令 scheme://user:pass@host
_URL_CREDENTIAL_RE = re.compile(r"(://)[^/@\s]{1,200}@")
# - URL query / 形如 key=value 的敏感参数
_QUERY_SECRET_RE = re.compile(
    r"(?i)\b(api_key|access_token|token|key|secret|password)=([^&\s\"']+)"
)


def _secret_values() -> List[str]:
    """收集当前环境里疑似密钥的变量值，长的先替换防止短值遮蔽长值。

    短于 4 字符的值不脱敏：太短容易误伤普通文本（如 ``key=1`` 里的 ``1``）。
    """
    values = []
    for name, value in os.environ.items():
        if not name.upper().endswith(_SECRET_ENV_SUFFIXES):
            continue
        text = (value or "").strip()
        if len(text) >= 4:
            values.append(text)
    values.sort(key=len, reverse=True)
    return values


def scrub(text) -> str:
    """返回脱敏后的文本：先抹配置密钥值，再抹 Bearer / URL 内嵌 / query 凭证。"""
    if not text:
        return ""
    out = str(text)
    for value in _secret_values():
        out = out.replace(value, _PLACEHOLDER)
    out = _BEARER_RE.sub(r"\1" + _PLACEHOLDER, out)
    out = _URL_CREDENTIAL_RE.sub(r"\1***@", out)
    out = _QUERY_SECRET_RE.sub(lambda m: f"{m.group(1)}=***", out)
    return out
