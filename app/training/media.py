"""训练资产图片读取：只允许 data/training 内的导入文件，禁止越界和符号链接逃逸。"""

from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import HTTPException
from fastapi.responses import FileResponse

from app.config import DATA_DIR

_THUMB_WIDTH = 384
_MAX_BYTES = 200 * 1024 * 1024
_MAX_PIXELS = 80_000_000

# 鉴权图片不写入可复用缓存：退出后台后浏览器不能再直接回放管理员看过的原图/缩略图。
_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def asset_root() -> Path:
    return (DATA_DIR / "training").resolve()


def resolve_asset(relpath: str) -> Path:
    """relpath 相对 DATA_DIR 登记（形如 training/assets/xx/yyy.jpg），必须落在 training 根内。"""
    root = asset_root()
    path = (DATA_DIR / relpath).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(400, "资产路径越界")
    if not path.is_file():
        raise HTTPException(404, "资产文件缺失")
    if path.stat().st_size > _MAX_BYTES:
        raise HTTPException(413, "资产文件过大")
    return path


def _thumbnail(path: Path, sha256: str) -> Path | None:
    """按资产内容哈希缓存 384 宽 JPEG；临时文件唯一命名，原子替换，原图不修改。"""
    thumb_dir = asset_root() / "thumbnails"
    target = thumb_dir / f"{sha256}-{_THUMB_WIDTH}.jpg"
    if target.is_file():
        return target
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    tmp: Path | None = None
    try:
        thumb_dir.mkdir(parents=True, exist_ok=True)
        with Image.open(path) as image:
            if image.width * image.height > _MAX_PIXELS:
                raise HTTPException(413, "图片像素过大")
            image = ImageOps.exif_transpose(image)
            if image.mode not in ("RGB", "L"):
                image = image.convert("RGB")
            image.thumbnail((_THUMB_WIDTH, _THUMB_WIDTH), Image.Resampling.LANCZOS)
            with tempfile.NamedTemporaryFile(
                dir=thumb_dir, prefix=f"{sha256[:12]}-", suffix=".part", delete=False,
            ) as handle:
                tmp = Path(handle.name)
            image.save(tmp, "JPEG", quality=82, optimize=True)
        tmp.replace(target)
        tmp = None
    except HTTPException:
        raise
    except Exception:
        return None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return target


def image_response(asset: dict, thumbnail: bool) -> FileResponse:
    path = resolve_asset(str(asset["relpath"]))
    if thumbnail:
        thumb = _thumbnail(path, str(asset["sha256"]))
        if thumb is not None:
            return FileResponse(thumb, media_type="image/jpeg", headers=_HEADERS)
    return FileResponse(
        path,
        media_type=asset.get("media_type") or None,
        headers=_HEADERS,
    )
