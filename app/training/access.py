"""训练数据中心只服务唯一管理员：评审专家和第二个管理员都不能访问。"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, Request

from app.auth import require_admin
from app.config import admin_usernames


def require_single_admin(request: Request) -> dict:
    admin = require_admin(request)
    allowed = admin_usernames()
    if len(allowed) != 1:
        raise HTTPException(403, "训练数据中心要求 ADMIN_USERNAMES 恰好配置一名管理员")
    if admin.get("username") not in allowed:
        raise HTTPException(403, "训练数据中心仅对唯一管理员开放")
    return admin


SingleAdmin = Annotated[dict, Depends(require_single_admin)]
