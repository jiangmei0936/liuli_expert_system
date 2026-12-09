"""Fixed managed-artifact identity for the privileged deployment executor."""

from __future__ import annotations

import hashlib
import json
import re
import stat
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from contracts.training_artifacts import file_sha256


class CandidateSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_id: str = Field(pattern=r"^candidate_[0-9a-f]{32}$")
    model_id: str = Field(pattern=r"^model_[0-9a-f]{32}$")
    checkpoint_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    inference_version: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    @property
    def job_id(self) -> str:
        return "train_" + self.model_id.removeprefix("model_")

    @property
    def run_relpath(self) -> str:
        return "training/runs/" + self.job_id

    @property
    def bundle_relpath(self) -> str:
        return self.run_relpath + "/model"


def model_files_plan(root: Path, model_id: str) -> dict:
    """Only self-contained run weights, never datasets, reports or baseline assets."""
    if not re.fullmatch(r"model_[0-9a-f]{32}", model_id):
        raise ValueError("只能删除本平台训练产物，基线不在可删除范围")
    root = root.resolve()
    run = root / "training/runs" / ("train_" + model_id.removeprefix("model_"))
    if run.resolve() != run or (run / "model").resolve() != run / "model":
        raise ValueError("模型目录不能通过符号链接指向其它资产")
    files = []
    for path in (run / "model/best.pt", run / "last_state.pt"):
        if path.is_symlink():
            raise ValueError("拒绝删除符号链接权重")
        if not path.exists():
            continue
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("模型权重必须是普通文件")
        files.append({
            "relpath": path.relative_to(root).as_posix(),
            "bytes": info.st_size, "sha256": file_sha256(path),
        })
    plan = {"model_id": model_id, "files": files, "logical_bytes": sum(item["bytes"] for item in files)}
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return {**plan, "plan_sha256": hashlib.sha256(encoded).hexdigest()}
