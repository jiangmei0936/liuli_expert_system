"""评分服务自身配置：独立进程环境，不读项目 ``.env`` / app.config。

本地 .pt 原生推理服务：只有权重路径、设备、TTA、线程数、模型身份、并发与
可选 Bearer 这些配置，没有任何 provider / OSS / runtime 依赖。
"""

from __future__ import annotations

import os
from pathlib import Path

# services/scorer/settings.py → parents[2] = 仓库根（镜像内 WORKDIR）
ROOT = Path(__file__).resolve().parents[2]


def _path(name: str, default: Path) -> Path:
    raw = (os.environ.get(name) or "").strip()
    path = Path(raw) if raw else default
    return path if path.is_absolute() else (ROOT / path).resolve()


def checkpoint_path() -> Path:
    return _path("SCORER_CHECKPOINT", ROOT / "data" / "scorer" / "model" / "best.pt")


def backbone_path() -> Path:
    return _path(
        "SCORER_BACKBONE", ROOT / "data" / "scorer" / "model" / "backbone"
    )


def model_device() -> str:
    device = (os.environ.get("SCORER_DEVICE") or "cpu").strip().lower()
    if device not in {"cpu", "cuda"}:
        raise RuntimeError(f"SCORER_DEVICE 只支持 cpu/cuda，实际: {device}")
    return device


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def model_tta() -> bool:
    raw = (os.environ.get("SCORER_TTA") or "1").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise RuntimeError(f"SCORER_TTA 只接受 1/0/true/false/yes/no/on/off，实际: {raw}")


def model_threads() -> int:
    raw = (os.environ.get("SCORER_THREADS") or "2").strip()
    try:
        threads = int(raw)
    except ValueError:
        raise RuntimeError(f"SCORER_THREADS 必须是正整数，实际: {raw}")
    if threads <= 0:
        raise RuntimeError(f"SCORER_THREADS 必须是正整数，实际: {raw}")
    return threads


def model_id() -> str:
    return (os.environ.get("SCORER_MODEL_ID") or "art-score-clip").strip()


def max_concurrency() -> int:
    return int(os.environ.get("SCORER_MAX_CONCURRENCY") or 2)


def model_kind() -> str:
    kind = (os.environ.get("SCORER_MODEL_KIND") or "native_pt").strip()
    if kind not in {"native_pt", "siglip2_ordinal8"}:
        raise RuntimeError(f"SCORER_MODEL_KIND 只支持 native_pt/siglip2_ordinal8，实际: {kind}")
    return kind


def bundle_path() -> Path:
    return _path("SCORER_BUNDLE", ROOT / "data" / "scorer" / "model")


def expected_checkpoint_sha256() -> str:
    return (os.environ.get("SCORER_EXPECTED_CHECKPOINT_SHA256") or "").strip() or None


def allow_synthetic() -> bool:
    raw = (os.environ.get("SCORER_ALLOW_SYNTHETIC") or "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE or not raw:
        return False
    raise RuntimeError(f"SCORER_ALLOW_SYNTHETIC 只接受布尔值，实际: {raw}")


def api_token() -> str:
    token = (os.environ.get("SCORER_API_TOKEN") or "").strip()
    token_file = (os.environ.get("SCORER_API_TOKEN_FILE") or "").strip()
    if token:
        return token
    if not token_file:
        return ""
    # 令牌文件配置了就必须存在且非空：fail closed，不回显内容
    try:
        lines = [
            line.strip()
            for line in Path(token_file).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    except OSError as exc:
        raise RuntimeError("SCORER_API_TOKEN_FILE 无法读取，拒绝放行匿名评分") from exc
    if not lines:
        raise RuntimeError("SCORER_API_TOKEN_FILE 为空，拒绝放行匿名评分")
    return lines[0]
