"""受控部署执行器的全部配置：仅环境变量，不接受任何请求侧路径/镜像/命令。"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

BIND = os.environ.get("MODEL_CONTROL_BIND", "127.0.0.1")
PORT = int(os.environ.get("MODEL_CONTROL_PORT", "8078"))

_raw = os.environ.get("MODEL_CONTROL_DATA_DIR")
if not _raw:
    raise RuntimeError("MODEL_CONTROL_DATA_DIR 必须指向训练数据根目录")
DATA_DIR = Path(_raw).resolve()

# 宿主侧同一数据根：executor 容器化运行时，给候选容器拼 bind 源必须用宿主路径
_raw_host = os.environ.get("MODEL_CONTROL_HOST_DATA_DIR")
HOST_DATA_DIR = Path(_raw_host).resolve() if _raw_host else DATA_DIR

TOKEN_FILE = os.environ.get("MODEL_CONTROL_TOKEN_FILE", "")
# 候选 scorer 只接入内部 docker 网络，绝不发布宿主端口
DOCKER_NETWORK = os.environ.get("MODEL_CONTROL_DOCKER_NETWORK", "")
# 固定的新 Siglip2 CPU 镜像标签：启动时解析并钉住本地 image ID
SCORER_IMAGE = os.environ.get("MODEL_CONTROL_SCORER_IMAGE", "")
# 宿主上给候选容器只读挂载的评分服务令牌文件
SCORER_TOKEN_FILE = os.environ.get("MODEL_CONTROL_SCORER_TOKEN_FILE", "")
# 宿主侧 bind 源：容器化运行时 DATA_DIR!=HOST_DATA_DIR，必须显式给出宿主绝对路径
HOST_SCORER_TOKEN_FILE = os.environ.get("MODEL_CONTROL_HOST_SCORER_TOKEN_FILE", "")
ALLOW_SYNTHETIC = os.environ.get("MODEL_CONTROL_ALLOW_SYNTHETIC", "") == "1"

CONTROL_DIRNAME = "training/control"
BACKEND_RELPATH = "training/control/scoring_backend.json"
SYNTHETIC_MARKER = ".liuli-synthetic-only"
MANAGED_LABEL = "liuli.managed"
CANDIDATE_LABEL = "liuli.candidate"
MODEL_LABEL = "liuli.model"
MAX_MANAGED_ACTIVE = 3
CANDIDATE_PORT = 8011
OWNER_LABEL = "liuli.owner"
OWNER_ID = hashlib.sha256(str(HOST_DATA_DIR).encode()).hexdigest()[:16]
READINESS_TIMEOUT = 300

MODEL_ID_RE = re.compile(r"^model_[0-9a-f]{32}$")
CANDIDATE_ID_RE = re.compile(r"^candidate_[0-9a-f]{32}$")


def tokens() -> set[str]:
    """Bearer 白名单：文件缺失或为空时拒绝一切，不放行匿名请求。"""
    if not TOKEN_FILE:
        return set()
    try:
        return {
            line.strip()
            for line in Path(TOKEN_FILE).read_text().splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }
    except OSError:
        return set()


def scorer_token() -> str:
    """与 scorer/Web 同一规则：首个非注释非空行，绝不回显。"""
    if not SCORER_TOKEN_FILE:
        return ""
    try:
        for line in Path(SCORER_TOKEN_FILE).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line
    except OSError:
        return ""
    return ""


def scorer_token_host_source() -> str:
    """候选容器 token bind 的宿主源路径：必须是宿主绝对路径。"""
    source = HOST_SCORER_TOKEN_FILE
    if not source:
        if DATA_DIR == HOST_DATA_DIR:
            source = SCORER_TOKEN_FILE
        else:
            raise RuntimeError("MODEL_CONTROL_HOST_SCORER_TOKEN_FILE 未配置")
    if source and not Path(source).is_absolute():
        raise RuntimeError("宿主 scorer 令牌 bind 源必须是绝对路径")
    return source


def require_scorer_token() -> None:
    if not scorer_token():
        raise RuntimeError("MODEL_CONTROL_SCORER_TOKEN_FILE 缺失或为空，拒绝启动")
    source = scorer_token_host_source()
    if DATA_DIR == HOST_DATA_DIR and not Path(source).is_file():
        raise RuntimeError("宿主 scorer 令牌 bind 源不存在")


def control_root() -> Path:
    return DATA_DIR / CONTROL_DIRNAME


def data_path(relpath: str) -> Path:
    """相对数据根的路径，拒绝绝对路径与符号链接逃逸。"""
    if Path(relpath).is_absolute():
        raise ValueError("只接受相对路径")
    path = (DATA_DIR / relpath).resolve()
    if not path.is_relative_to(DATA_DIR.resolve()):
        raise ValueError("数据路径越界")
    return path


def host_bind(relpath: str) -> str:
    """候选容器 bind 源：宿主数据根视角下的同一相对路径。"""
    if Path(relpath).is_absolute():
        raise ValueError("只接受相对路径")
    base = HOST_DATA_DIR.resolve()
    path = (base / relpath).resolve()
    if not path.is_relative_to(base):
        raise ValueError("宿主路径越界")
    return str(path)


def safe_model_id(model_id: str) -> str:
    if not MODEL_ID_RE.fullmatch(model_id or ""):
        raise ValueError("模型 ID 格式无效")
    return model_id


def safe_candidate_id(candidate_id: str) -> str:
    if not CANDIDATE_ID_RE.fullmatch(candidate_id or ""):
        raise ValueError("候选 ID 格式无效")
    return candidate_id
