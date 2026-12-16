"""评语生成任务编排：文件保存、多模型并发执行与单槽重试。"""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Sequence

from app.common.redact import scrub
from app.config import DATA_DIR
from app.critique import config as critique_config
from app.critique import providers, storage
from app.db import data_file

logger = logging.getLogger("eval_image.critique")

_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".heic", ".heif"}


def _save_upload(raw: bytes, filename: str) -> str:
    day = date.today().isoformat()
    target_dir = DATA_DIR / "critiques" / day
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = Path(filename).suffix.lower() or ".jpg"
    if suffix not in _IMAGE_SUFFIXES:
        suffix = ".jpg"
    stem = Path(filename).stem[:60] or "artwork"
    dest = target_dir / f"{stem}__{uuid.uuid4().hex[:10]}{suffix}"
    dest.write_bytes(raw)
    return str(dest.relative_to(DATA_DIR))


def _unlink_relpath(relpath: str) -> None:
    if not relpath:
        return
    try:
        path = data_file(relpath)
        if path.is_file():
            path.unlink()
    except (ValueError, OSError):
        pass


def _run_one_slot(result_id: str, slot_cfg: Dict[str, Any], image_path: Path) -> None:
    try:
        outcome = providers.generate_critique(slot_cfg, image_path)
        storage.update_result(
            result_id,
            status="done",
            content_md=outcome["content_md"],
            reasoning_text=outcome.get("reasoning_text", ""),
            latency_ms=outcome.get("latency_ms"),
            usage=outcome.get("usage"),
        )
    except providers.CritiqueProviderError as exc:
        err = scrub(str(exc))[:500]
        logger.warning("[Critique] slot=%s result=%s failed: %s", slot_cfg["slot"], result_id, err)
        storage.update_result(result_id, status="failed", error=err)
    except Exception as exc:
        err = scrub(str(exc) or exc.__class__.__name__)[:500]
        logger.exception("[Critique] unexpected error slot=%s result=%s", slot_cfg["slot"], result_id)
        storage.update_result(result_id, status="failed", error=f"生成异常: {err}")


def _dispatch_parallel(jobs: List[tuple[str, Dict[str, Any], Path]]) -> None:
    def _coordinator() -> None:
        workers = max(1, min(4, len(jobs)))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="critique") as pool:
            futures = [pool.submit(_run_one_slot, rid, cfg, path) for rid, cfg, path in jobs]
            for fut in futures:
                try:
                    fut.result()
                except Exception:
                    logger.exception("[Critique] worker future crashed")

    threading.Thread(target=_coordinator, daemon=True, name="critique-dispatch").start()


def resolve_selected_slots(requested: Sequence[str]) -> List[Dict[str, Any]]:
    """校验用户勾选的模型槽位：必须非空，且均为后台已启用并就绪的模型。"""
    deduped: List[str] = []
    for raw in requested:
        slot = str(raw or "").strip().lower()
        if slot and slot not in deduped:
            deduped.append(slot)
    if not deduped:
        raise ValueError("请至少选择一个已启用的模型")

    all_slots = {cfg["slot"]: cfg for cfg in critique_config.load_all_slots()}
    selected: List[Dict[str, Any]] = []
    for slot in deduped:
        cfg = all_slots.get(slot)
        if not cfg:
            raise ValueError(f"未知模型：{slot}")
        if not cfg["enabled"]:
            raise ValueError(f"模型「{cfg['label']}」未在后台启用")
        pub = critique_config.public_user_slot(cfg)
        if not pub["ready"]:
            raise ValueError(f"模型「{cfg['label']}」尚未就绪：{pub['ready_reason']}")
        selected.append(cfg)
    return selected


def start_generation(
    *,
    user_id: str,
    raw_bytes: bytes,
    filename: str,
    slots: Sequence[str],
    sync_for_test: bool = False,
) -> Dict[str, Any]:
    """保存上传图片并并发启动所选模型生成评语。"""
    selected = resolve_selected_slots(slots)
    relpath = _save_upload(raw_bytes, filename)
    image_path = data_file(relpath)
    specs = [
        {
            "slot": cfg["slot"],
            "label": cfg["label"],
            "model": cfg["model"],
            "thinking_level": cfg["thinking_level"],
            "prompt_used": cfg["default_prompt"] if cfg["needs_prompt"] else "",
        }
        for cfg in selected
    ]
    task = storage.create_task(
        user_id=user_id,
        relpath=relpath,
        original_name=filename,
        md5=hashlib.md5(raw_bytes).hexdigest(),
        slot_specs=specs,
    )
    by_slot = {cfg["slot"]: cfg for cfg in selected}
    jobs = [(r["id"], by_slot[r["slot"]], image_path) for r in task["results"]]
    if sync_for_test:
        for rid, cfg, path in jobs:
            _run_one_slot(rid, cfg, path)
        return storage.get_task(task["id"]) or task
    _dispatch_parallel(jobs)
    return task


def retry_slot(
    *,
    task_id: str,
    user_id: str,
    slot: str,
    sync_for_test: bool = False,
) -> Dict[str, Any]:
    """对同一张已上传作品重试单个模型槽位。"""
    task = storage.get_task(task_id)
    if not task or task["user_id"] != user_id:
        raise LookupError("评语记录不存在")
    selected = resolve_selected_slots([slot])
    cfg = selected[0]
    image_path = data_file(task["relpath"])
    if not image_path.is_file():
        raise ValueError("原图文件缺失，无法重试")
    result = storage.reset_result_for_retry(
        task_id=task_id,
        slot=cfg["slot"],
        model_label=cfg["label"],
        model_id=cfg["model"],
        thinking_level=cfg["thinking_level"],
        prompt_used=cfg["default_prompt"] if cfg["needs_prompt"] else "",
    )
    if sync_for_test:
        _run_one_slot(result["id"], cfg, image_path)
    else:
        _dispatch_parallel([(result["id"], cfg, image_path)])
    return storage.get_task(task_id) or task


def delete_user_task(task_id: str, *, user_id: str) -> bool:
    removed = storage.delete_task(task_id, user_id=user_id)
    if not removed:
        return False
    _unlink_relpath(removed.get("relpath") or "")
    return True
