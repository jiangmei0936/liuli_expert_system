"""Verified, non-overwriting copies of user-provided baseline assets."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from pathlib import Path


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verified_copy(source: Path, destination: Path, expected: str | None = None) -> str:
    expected = expected or sha256(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if not destination.is_file() or sha256(destination) != expected:
            raise ValueError(f"目标文件存在但内容不同，禁止覆盖：{destination.name}")
        return expected
    temporary = tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".import-", delete=False)
    try:
        with temporary, source.open("rb") as stream:
            shutil.copyfileobj(stream, temporary, length=1024 * 1024)
            temporary.flush()
            os.fsync(temporary.fileno())
        if sha256(Path(temporary.name)) != expected:
            raise ValueError("复制内容校验失败")
        os.chmod(temporary.name, 0o444)
        os.replace(temporary.name, destination)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
    return expected


def immutable_text(destination: Path, content: str) -> str:
    encoded = content.encode("utf-8")
    expected = hashlib.sha256(encoded).hexdigest()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if sha256(destination) != expected:
            raise ValueError(f"版本文件内容冲突，禁止覆盖：{destination.name}")
        return expected
    temporary = tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".manifest-", delete=False)
    try:
        with temporary:
            temporary.write(encoded)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary.name, 0o444)
        os.replace(temporary.name, destination)
    finally:
        Path(temporary.name).unlink(missing_ok=True)
    return expected
