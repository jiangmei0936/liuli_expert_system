"""用户名密码 + Cookie 会话。

前台专家和后台管理员是两套完全独立的身份：Cookie 名不同、会话 scope 不同，
管理员登不进评价页，专家登不进后台，同一浏览器可以两边同时开着互不顶号。
管理员身份只由 ADMIN_USERNAMES 决定，后台界面里改不了。
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
from typing import Dict, Optional, Tuple

from fastapi import HTTPException, Request, Response

from app.config import (
    ADMIN_COOKIE_NAME,
    ADMIN_SCOPE,
    COOKIE_NAME,
    PASSWORD_MIN_LEN,
    SESSION_DAYS,
    USERNAME_MAX_LEN,
    USERNAME_MIN_LEN,
    USER_SCOPE,
    admin_bootstrap_password,
    admin_password_reset,
    admin_usernames,
)
from app.db import (
    create_session,
    create_user,
    delete_session,
    delete_user_sessions,
    get_session_user,
    get_user_by_username,
    public_user,
    sync_admin_flags,
    update_user_password,
)

_USERNAME_RE = re.compile(r"^[\w\u4e00-\u9fff-]{2,32}$")
_PBKDF2_ROUNDS = 260000


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, rounds_text, salt_hex, digest_hex = stored.split("$", 3)
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    rounds = int(rounds_text)
    salt = bytes.fromhex(salt_hex)
    expected = bytes.fromhex(digest_hex)
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return hmac.compare_digest(actual, expected)


def validate_username(username: str) -> str:
    name = (username or "").strip()
    if len(name) < USERNAME_MIN_LEN or len(name) > USERNAME_MAX_LEN:
        raise HTTPException(400, f"用户名长度需 {USERNAME_MIN_LEN}–{USERNAME_MAX_LEN} 个字符")
    if not _USERNAME_RE.match(name):
        raise HTTPException(400, "用户名仅支持中文、字母、数字、下划线和短横线")
    return name


def validate_password(password: str) -> str:
    if not password or len(password) < PASSWORD_MIN_LEN:
        raise HTTPException(400, f"密码至少 {PASSWORD_MIN_LEN} 位")
    return password


def create_account(username: str, password: str, *, is_admin: bool = False) -> Dict:
    """建号的唯一入口，前台自助注册和后台开号都走这里。"""
    name = validate_username(username)
    secret = validate_password(password)
    if get_user_by_username(name):
        raise HTTPException(400, "用户名已被注册")
    return public_user(create_user(name, hash_password(secret), is_admin=is_admin))


def register_user(username: str, password: str) -> Dict:
    name = validate_username(username)
    if name in admin_usernames():
        raise HTTPException(400, "该用户名是后台保留账号，请换一个")
    return create_account(name, password)


def bootstrap_admins() -> None:
    """按 ADMIN_USERNAMES 补齐管理员账号，缺的用 ADMIN_PASSWORD 建出来。"""
    names = admin_usernames()
    reset = admin_password_reset()
    for name in names:
        existing = get_user_by_username(name)
        if existing:
            if reset:
                update_user_password(existing["id"], hash_password(admin_bootstrap_password()))
                delete_user_sessions(existing["id"])
            continue
        try:
            create_account(name, admin_bootstrap_password(), is_admin=True)
        except HTTPException as exc:
            raise RuntimeError(
                f"管理员账号 {name} 创建失败：{exc.detail}（检查 ADMIN_USERNAMES / ADMIN_PASSWORD）"
            ) from exc
    sync_admin_flags(names)


def _authenticate(username: str, password: str) -> Dict:
    name = validate_username(username)
    user = get_user_by_username(name)
    if not user or not verify_password(password, user["password_hash"]):
        raise HTTPException(400, "用户名或密码错误")
    if user.get("disabled"):
        raise HTTPException(403, "该账号已被管理员停用")
    return user


def login_user(username: str, password: str) -> Tuple[Dict, str]:
    """前台评价台登录。管理员账号不参与评价，一律挡在门外。"""
    user = _authenticate(username, password)
    if user.get("is_admin"):
        raise HTTPException(403, "管理员账号不参与评价，请到 /admin 后台登录")
    token = secrets.token_urlsafe(32)
    create_session(user["id"], token, USER_SCOPE)
    return public_user(user), token


def login_admin(username: str, password: str) -> Tuple[Dict, str]:
    """后台登录，只认 ADMIN_USERNAMES 里的账号。"""
    user = _authenticate(username, password)
    if not user.get("is_admin"):
        raise HTTPException(403, "该账号不是管理员，请用专家账号从前台登录")
    token = secrets.token_urlsafe(32)
    create_session(user["id"], token, ADMIN_SCOPE)
    return public_user(user), token


def set_session_cookie(response: Response, token: str) -> None:
    _write_cookie(response, COOKIE_NAME, token)


def set_admin_cookie(response: Response, token: str) -> None:
    _write_cookie(response, ADMIN_COOKIE_NAME, token)


def _write_cookie(response: Response, name: str, token: str) -> None:
    response.set_cookie(
        name,
        token,
        max_age=SESSION_DAYS * 24 * 3600,
        httponly=True,
        samesite="lax",
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def clear_admin_cookie(response: Response) -> None:
    response.delete_cookie(ADMIN_COOKIE_NAME, path="/")


def current_user(request: Request) -> Optional[Dict]:
    user = _session_user(request, COOKIE_NAME, USER_SCOPE)
    if not user or user.get("is_admin") or user.get("disabled"):
        return None
    return public_user(user)


def current_admin(request: Request) -> Optional[Dict]:
    user = _session_user(request, ADMIN_COOKIE_NAME, ADMIN_SCOPE)
    if not user or not user.get("is_admin") or user.get("disabled"):
        return None
    return public_user(user)


def _session_user(request: Request, cookie_name: str, scope: str) -> Optional[Dict]:
    token = request.cookies.get(cookie_name)
    if not token:
        return None
    return get_session_user(token, scope)


def require_user(request: Request) -> Dict:
    user = current_user(request)
    if not user:
        raise HTTPException(401, "请先登录")
    return user


def require_admin(request: Request) -> Dict:
    admin = current_admin(request)
    if not admin:
        raise HTTPException(401, "请先用管理员账号登录后台")
    return admin


def logout_user(request: Request) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        delete_session(token)


def logout_admin(request: Request) -> None:
    token = request.cookies.get(ADMIN_COOKIE_NAME)
    if token:
        delete_session(token)
