"""评语生成板块 FastAPI 路由：前台专家生成/历史/反馈 + 后台模型配置/测试/总览。"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.auth import current_admin, current_user, require_admin, require_user
from app.common.redact import scrub
from app.critique import config as critique_config
from app.critique import providers, service, storage
from app.db import data_file

router = APIRouter(tags=["critique"])
admin_router = APIRouter(prefix="/api/admin/critique", tags=["admin-critique"])

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
}


def _serve_critique_media(path: Path, width: int = 0):
    headers = {
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    }
    if width > 0:
        capped = min(width, 1600)
        try:
            from PIL import Image, ImageOps

            try:
                import pillow_heif

                pillow_heif.register_heif_opener()
            except ImportError:
                pass
            with Image.open(path) as raw_img:
                if raw_img.width > capped:
                    img = ImageOps.exif_transpose(raw_img)
                    if img.mode not in ("RGB", "L"):
                        img = img.convert("RGB")
                    height = max(1, round(img.height * capped / float(img.width)))
                    img.thumbnail((capped, height), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    img.save(buf, "JPEG", quality=82, optimize=True)
                    return Response(content=buf.getvalue(), media_type="image/jpeg", headers=headers)
        except Exception:
            pass
    return FileResponse(
        path,
        media_type=_MIME_BY_SUFFIX.get(path.suffix.lower()),
        headers=headers,
    )


class FeedbackBody(BaseModel):
    vote: str = Field(default="")
    note: str = Field(default="", max_length=1000)


class SlotUpdateBody(BaseModel):
    label: Optional[str] = None
    enabled: Optional[bool] = None
    base_url: Optional[str] = None
    model: Optional[str] = None
    thinking_level: Optional[str] = None
    default_prompt: Optional[str] = None
    template_id: Optional[str] = None
    art_type: Optional[str] = None
    province: Optional[str] = None
    include_score: Optional[bool] = None
    max_tokens: Optional[int] = None
    timeout_sec: Optional[int] = None
    api_key: Optional[str] = None
    clear_api_key: bool = False


def _validate_image(raw: bytes) -> None:
    if not raw:
        raise HTTPException(400, "上传文件为空")
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, "图片不能超过 20MB")
    try:
        from PIL import Image, ImageOps

        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        img = Image.open(io.BytesIO(raw))
        img.verify()
        img = Image.open(io.BytesIO(raw))
        orientation = img.getexif().get(274, 1)
        if orientation and orientation != 1:
            img = ImageOps.exif_transpose(img)
        width, height = img.size
    except Exception as exc:
        raise HTTPException(400, "不是有效图片") from exc
    if width < 64 or height < 64:
        raise HTTPException(400, "图片尺寸过小（需 ≥ 64×64）")


def _parse_slots(raw: str) -> List[str]:
    text = (raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x) for x in parsed]
        except ValueError as exc:
            raise HTTPException(400, "模型参数格式错误") from exc
    return [part.strip() for part in text.split(",") if part.strip()]


def _strip_task_internal(task: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(task)
    out.pop("relpath", None)
    return out


# ── 前台专家接口 ─────────────────────────────────────────────


@router.get("/api/critique/models")
def api_critique_models(_user: Dict = Depends(require_user)) -> Dict[str, Any]:
    """返回后台已启用的评语模型清单供专家勾选。"""
    enabled = [
        critique_config.public_user_slot(cfg)
        for cfg in critique_config.load_all_slots()
        if cfg["enabled"]
    ]
    return {"ok": True, "models": enabled}


@router.post("/api/critique/tasks")
async def api_create_critique_task(
    file: UploadFile = File(...),
    slots: str = Form(""),
    user: Dict = Depends(require_user),
) -> Dict[str, Any]:
    raw = await file.read()
    _validate_image(raw)
    filename = Path(file.filename or "artwork.jpg").name
    requested = _parse_slots(slots)
    try:
        task = service.start_generation(
            user_id=user["id"],
            raw_bytes=raw,
            filename=filename,
            slots=requested,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "task": _strip_task_internal(task)}


@router.get("/api/critique/tasks")
def api_list_critique_tasks(
    limit: int = 12,
    offset: int = 0,
    slots: str = "",
    user: Dict = Depends(require_user),
) -> Dict[str, Any]:
    capped = max(1, min(100, int(limit)))
    skip = max(0, int(offset))
    slot_filter = [s.strip() for s in (slots or "").split(",") if s.strip()]
    tasks, total = storage.list_tasks_by_user(
        user["id"], limit=capped, offset=skip, slots=slot_filter or None
    )
    return {
        "ok": True,
        "tasks": tasks,
        "total": total,
        "limit": capped,
        "offset": skip,
        "filtered_slots": slot_filter,
    }


@router.get("/api/critique/tasks/{task_id}")
def api_get_critique_task(task_id: str, request: Request) -> Dict[str, Any]:
    user = current_user(request)
    admin = current_admin(request)
    if not user and not admin:
        raise HTTPException(401, "请先登录")
    task = storage.get_task(task_id)
    if not task:
        raise HTTPException(404, "评语记录不存在")
    if not admin and (not user or task["user_id"] != user["id"]):
        raise HTTPException(404, "评语记录不存在")
    return {"ok": True, "task": _strip_task_internal(task)}


@router.post("/api/critique/tasks/{task_id}/retry/{slot}")
def api_retry_critique_slot(
    task_id: str,
    slot: str,
    user: Dict = Depends(require_user),
) -> Dict[str, Any]:
    try:
        task = service.retry_slot(task_id=task_id, user_id=user["id"], slot=slot)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "task": _strip_task_internal(task)}


@router.delete("/api/critique/tasks/{task_id}")
def api_delete_critique_task(
    task_id: str,
    user: Dict = Depends(require_user),
) -> Dict[str, Any]:
    if not service.delete_user_task(task_id, user_id=user["id"]):
        raise HTTPException(404, "评语记录不存在")
    return {"ok": True, "id": task_id}


@router.post("/api/critique/results/{result_id}/feedback")
def api_critique_feedback(
    result_id: str,
    body: FeedbackBody,
    user: Dict = Depends(require_user),
) -> Dict[str, Any]:
    vote = (body.vote or "").strip().lower()
    if vote not in ("", "up", "down"):
        raise HTTPException(400, "反馈投票只支持 up / down / 空")
    note = (body.note or "").strip()
    updated = storage.set_result_feedback(
        result_id, user_id=user["id"], vote=vote, note=note
    )
    if not updated:
        raise HTTPException(404, "评语结果不存在")
    return {"ok": True, "result": updated}


@router.get("/media/critique/{task_id}")
def media_critique(task_id: str, request: Request, w: int = 0):
    user = current_user(request)
    admin = current_admin(request)
    if not user and not admin:
        raise HTTPException(401, "请先登录")
    task = storage.get_task(task_id)
    if not task:
        raise HTTPException(404, "评语记录不存在")
    if not admin and (not user or task["user_id"] != user["id"]):
        raise HTTPException(404, "评语记录不存在")
    path = data_file(task["relpath"])
    if not path.is_file():
        raise HTTPException(404, "图片文件缺失")
    return _serve_critique_media(path, max(0, w))


# ── 管理后台接口 ─────────────────────────────────────────────


@admin_router.get("/models")
def api_admin_critique_models(_admin: Dict = Depends(require_admin)) -> Dict[str, Any]:
    slots = [
        critique_config.public_admin_slot(cfg)
        for cfg in critique_config.load_all_slots()
    ]
    return {
        "ok": True,
        "models": slots,
        "thinking_labels": critique_config.THINKING_LABELS,
        "default_prompt_template": critique_config.DEFAULT_CRITIQUE_PROMPT,
    }


@admin_router.put("/models/{slot}")
def api_admin_update_critique_model(
    slot: str,
    body: SlotUpdateBody,
    _admin: Dict = Depends(require_admin),
) -> Dict[str, Any]:
    patch = body.model_dump(exclude_unset=True)
    try:
        updated = critique_config.update_slot(slot, patch)
    except critique_config.CritiqueConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "model": critique_config.public_admin_slot(updated)}


@admin_router.post("/models/{slot}/test")
def api_admin_test_critique_model(
    slot: str,
    _admin: Dict = Depends(require_admin),
) -> Dict[str, Any]:
    try:
        cfg = critique_config.load_slot(slot)
    except critique_config.CritiqueConfigError as exc:
        raise HTTPException(404, str(exc)) from exc
    try:
        report = providers.test_connection(cfg)
    except providers.CritiqueProviderError as exc:
        raise HTTPException(502, scrub(str(exc))[:400]) from exc
    return report


@admin_router.get("/overview")
def api_admin_critique_overview(
    slot: Optional[str] = None,
    vote: Optional[str] = None,
    limit: int = 100,
    _admin: Dict = Depends(require_admin),
) -> Dict[str, Any]:
    data = storage.admin_overview(slot=slot, vote=vote, limit=limit)
    return {"ok": True, **data}
