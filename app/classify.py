"""原图按画种 / 题材分目录；文件名编码与目录名对照。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from app.config import ORIGINALS_DIR

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".heic", ".heif"}

CATEGORY_FOLDERS = {
    "sketch": "素描",
    "color": "色彩",
    "speed_sketch": "速写",
}

SUBCATEGORY_FOLDERS = {
    ("sketch", "still_life"): "静物",
    ("sketch", "portrait"): "头像",
    ("sketch", "plaster_portrait"): "石膏头像",
    ("sketch", "plaster_geometry"): "石膏几何体",
    ("color", "still_life"): "静物",
    ("color", "portrait"): "头像",
    ("color", "landscape"): "风景",
    ("speed_sketch", "no_scene"): "无场景",
    ("speed_sketch", "with_scene"): "有场景",
}

# 速写文件名里的单人/双人，生成参数仍走无场景，但目录分开。
PREFIX_FOLDERS: List[Tuple[str, str, str, str, str]] = [
    ("SM-SGTX", "素描", "石膏头像", "sketch", "plaster_portrait"),
    ("SM-ZRTX", "素描", "头像", "sketch", "portrait"),
    ("SM-JW", "素描", "静物", "sketch", "still_life"),
    ("SC-JW", "色彩", "静物", "color", "still_life"),
    ("SC-FJ", "色彩", "风景", "color", "landscape"),
    ("SX-DUR", "速写", "双人", "speed_sketch", "no_scene"),
    ("SX-DR", "速写", "单人", "speed_sketch", "no_scene"),
    ("SX-CJ", "速写", "场景", "speed_sketch", "with_scene"),
]

FOLDER_PRESET: Dict[Tuple[str, str], Tuple[str, str]] = {
    ("素描", "静物"): ("sketch", "still_life"),
    ("素描", "头像"): ("sketch", "portrait"),
    ("素描", "石膏头像"): ("sketch", "plaster_portrait"),
    ("素描", "石膏几何体"): ("sketch", "plaster_geometry"),
    ("色彩", "静物"): ("color", "still_life"),
    ("色彩", "头像"): ("color", "portrait"),
    ("色彩", "风景"): ("color", "landscape"),
    ("速写", "单人"): ("speed_sketch", "no_scene"),
    ("速写", "双人"): ("speed_sketch", "no_scene"),
    ("速写", "场景"): ("speed_sketch", "with_scene"),
    ("速写", "无场景"): ("speed_sketch", "no_scene"),
    ("速写", "有场景"): ("speed_sketch", "with_scene"),
    ("sketch", "still_life"): ("sketch", "still_life"),
    ("sketch", "portrait"): ("sketch", "portrait"),
    ("sketch", "plaster_portrait"): ("sketch", "plaster_portrait"),
    ("sketch", "plaster_geometry"): ("sketch", "plaster_geometry"),
    ("color", "still_life"): ("color", "still_life"),
    ("color", "portrait"): ("color", "portrait"),
    ("color", "landscape"): ("color", "landscape"),
    ("speed_sketch", "no_scene"): ("speed_sketch", "no_scene"),
    ("speed_sketch", "with_scene"): ("speed_sketch", "with_scene"),
}

UNCLASSIFIED_FOLDER = "未分类"


def folder_names(category: str, subcategory: str) -> Tuple[str, str]:
    category_folder = CATEGORY_FOLDERS.get(category, category)
    subcategory_folder = SUBCATEGORY_FOLDERS.get((category, subcategory), subcategory)
    return category_folder, subcategory_folder


def original_dir(category: str, subcategory: str) -> Path:
    category_folder, subcategory_folder = folder_names(category, subcategory)
    path = ORIGINALS_DIR / category_folder / subcategory_folder
    path.mkdir(parents=True, exist_ok=True)
    return path


def generated_dir(kind: str, category: str, subcategory: str) -> Path:
    from app.config import GENERATED_DIR

    category_folder, subcategory_folder = folder_names(category, subcategory)
    kind_folder = "作画" if kind == "generate" else "改画"
    path = GENERATED_DIR / kind_folder / category_folder / subcategory_folder
    path.mkdir(parents=True, exist_ok=True)
    return path


def classify_filename(filename: str) -> Optional[Tuple[str, str, str, str]]:
    stem = Path(filename).name.upper()
    for prefix, category_folder, subcategory_folder, category, subcategory in PREFIX_FOLDERS:
        if stem.startswith(prefix + "-") or stem.startswith(prefix + "_"):
            return category_folder, subcategory_folder, category, subcategory
        if stem.startswith(prefix) and len(stem) > len(prefix) and stem[len(prefix)] in "-_.":
            return category_folder, subcategory_folder, category, subcategory
    return None


def preset_from_folders(category_folder: str, subcategory_folder: str) -> Optional[Tuple[str, str]]:
    return FOLDER_PRESET.get((category_folder, subcategory_folder))


def classify_path(path: Path) -> Optional[Tuple[str, str]]:
    try:
        relative = path.resolve().relative_to(ORIGINALS_DIR.resolve())
    except ValueError:
        return classify_from_name_only(path.name)
    parts = relative.parts
    if len(parts) >= 3:
        preset = preset_from_folders(parts[0], parts[1])
        if preset:
            return preset
    named = classify_from_name_only(path.name)
    return named


def classify_from_name_only(filename: str) -> Optional[Tuple[str, str]]:
    parsed = classify_filename(filename)
    if not parsed:
        return None
    return parsed[2], parsed[3]


def organize_loose_originals() -> List[str]:
    """把 originals 根目录里带前缀的图归入 画种/题材 子目录。"""
    ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
    moved: List[str] = []
    for path in sorted(ORIGINALS_DIR.iterdir()):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        parsed = classify_filename(path.name)
        if parsed:
            category_folder, subcategory_folder, _category, _subcategory = parsed
            dest_dir = ORIGINALS_DIR / category_folder / subcategory_folder
        else:
            dest_dir = ORIGINALS_DIR / UNCLASSIFIED_FOLDER
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / path.name
        if dest.exists():
            continue
        shutil.move(str(path), str(dest))
        moved.append(str(dest.relative_to(ORIGINALS_DIR)))
    return moved


def iter_original_images() -> List[Path]:
    organize_loose_originals()
    files: List[Path] = []
    for path in ORIGINALS_DIR.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        try:
            relative = path.resolve().relative_to(ORIGINALS_DIR.resolve())
        except ValueError:
            continue
        if relative.parts and relative.parts[0] == UNCLASSIFIED_FOLDER:
            continue
        files.append(path)
    return sorted(files)
