"""反馈核实图片：仅服务 adjudication 认可的数据目录内路径，缩略图内存生成不留盘。"""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image, ImageOps
from fastapi import HTTPException
from fastapi.responses import FileResponse, Response

_THUMB_WIDTH = 384
_MAX_BYTES = 80 * 1024 * 1024  # 与核实核心一致的安全上限
_MAX_PIXELS = 100_000_000

# 与样本图一致的防缓存策略：鉴权图片不留可复用副本
_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}

# 浏览器能直接解码的格式原样回传；HEIF/TIFF 等平台原始格式转成 JPEG 展示件（不改源文件）
_BROWSER_MIME = {
    "JPEG": "image/jpeg", "MPO": "image/jpeg", "PNG": "image/png",
    "WEBP": "image/webp", "BMP": "image/bmp", "GIF": "image/gif",
}


def _path(feedback: dict) -> Path:
    from app.training import adjudication

    try:
        path = adjudication.input_path(feedback)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not path.is_file():
        raise HTTPException(404, "图片文件缺失")
    if path.stat().st_size > _MAX_BYTES:
        raise HTTPException(413, "图片文件过大")
    return path


def _open(path: Path):
    """原图也过像素上限与可解码校验：先读头判尺寸再解码，坏图/超限 400/413。"""
    try:
        image = Image.open(path)
    except Image.DecompressionBombError as exc:
        raise HTTPException(413, "图片像素过大") from exc
    except Exception as exc:
        raise HTTPException(400, "图片无法解码") from exc
    try:
        # 先按头部尺寸挡超限图，再完整解码，避免解码阶段先吃内存
        if image.width * image.height > _MAX_PIXELS:
            raise HTTPException(413, "图片像素过大")
        image.load()  # 截断/损坏的图片在这里暴露
    except Image.DecompressionBombError as exc:
        image.close()
        raise HTTPException(413, "图片像素过大") from exc
    except Exception as exc:
        image.close()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(400, "图片无法解码") from exc
    return image


def _jpeg(image, width: int | None = None) -> bytes:
    image = ImageOps.exif_transpose(image)
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    if width:
        image.thumbnail((width, width), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=88, optimize=True)
    return buffer.getvalue()


def feedback_image(feedback: dict, thumbnail: bool) -> Response:
    path = _path(feedback)
    if thumbnail:
        with _open(path) as image:
            return Response(
                content=_jpeg(image, _THUMB_WIDTH), media_type="image/jpeg", headers=_HEADERS,
            )
    with _open(path) as image:
        kind = (image.format or "").upper()
        if kind not in _BROWSER_MIME:
            # 浏览器不认的平台原始格式（HEIF/TIFF 等）：只派生展示件，源文件不改
            return Response(
                content=_jpeg(image), media_type="image/jpeg", headers=_HEADERS,
            )
    return FileResponse(path, media_type=_BROWSER_MIME[kind], headers=_HEADERS)
